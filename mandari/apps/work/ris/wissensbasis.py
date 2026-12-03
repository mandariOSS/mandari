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
* **Nur Dokumente, die die ganze Organisation sehen darf** (Sichtbarkeit „Organisation“) und die die fragende Person
  selbst öffnen darf (``Motion.visible_to``, also nur mit „Dokumente ansehen“), keine privaten oder nur geteilten.
* **Nur beschlossene Fassungen:** Status freigegeben, eingereicht, bei der Verwaltung, auf der Tagesordnung,
  beschlossen, erledigt oder abgelehnt, ohne Wasserzeichen „Entwurf“. Entwürfe, Dokumente in interner oder externer
  Absprache, Gelöschtes, Archiviertes und Zurückgezogenes nie. Stand ist immer der aktuelle Inhalt: Eine neue Fassung
  ersetzt die ältere.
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
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from html import unescape
from typing import TYPE_CHECKING, Any, Final, cast

from django.urls import reverse
from django.utils import timezone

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
#: Status beschlossener Fassungen: nur sie gelten als Haltung der Fraktion (Entwürfe und Absprachen nie)
ZITIERBAR: Final = ("approved", "submitted", "at_admin", "on_agenda", "adopted", "completed", "rejected")
#: So viel Text (HTML) liest eine Suche höchstens, über alle Dokumente zusammen
MAX_ZEICHEN_GESAMT: Final = 5_000_000
#: Ersatz für Kontaktdaten in Abschnitten (Pressekontakt unter Pressemitteilungen)
ENTFERNT: Final = "[Kontakt entfernt]"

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

#: Marken, nach denen eine neue Zeile beginnt
_ZEILENENDE: Final = frozenset(
    {"/p", "/h1", "/h2", "/h3", "/h4", "/h5", "/h6", "/li", "/blockquote", "/tr", "/div", "br"}
)
_SEITENUMBRUCH: Final = re.compile(r"<div[^>]{0,200}data-page-break[^>]{0,200}>\s*</div>", re.IGNORECASE)
_WORT: Final = re.compile(r"[a-zäöüß0-9]{3,}")


def zugelassen(organization: Any) -> bool:
    """
    Dürfen Inhalte dieser Organisation an ihren KI-Endpunkt? Mit eigenem Schlüssel entscheidet sie selbst (sie hat den
    Anbieter gewählt); mit dem Endpunkt der Plattform nur, wenn die KI in Work an ist und der Betrieb eigene Quellen
    zugelassen hat.
    """
    if organization is None or not getattr(organization, "ai_enabled", False):
        return False
    if organization.get_ai_api_key():
        return True
    from apps.common.models import AISettings

    ki = AISettings.get_settings()
    return bool(ki.enabled and ki.work_eigene_quellen)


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
        eintraege: list[tuple[uuid.UUID | None, bool, bool]] = []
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


def verfuegbar(organization: Any, membership: Any) -> bool:
    """
    Bietet die Recherche der Person das Werkzeug an? Zugelassen, die Person darf Dokumente ansehen, und mindestens ein
    Ordner ist freigegeben.
    """
    if membership is None or getattr(membership, "is_guest", False) or not membership.has_permission("motions.view"):
        return False
    return zugelassen(organization) and bool(freigegebene_ordner(organization))


def dokumente(organization: Any, membership: Any) -> Iterator[Motion]:
    """
    Dokumente, die zitiert werden dürfen (siehe Moduldoku) und die die Person selbst sieht, die zuletzt geänderten
    zuerst. Gelesen wird nur, was die Suche braucht, Stück für Stück, höchstens ``MAX_DOKUMENTE``.
    """
    from apps.work.motions.models import Motion

    ordner = freigegebene_ordner(organization)
    if not ordner or membership is None:
        return iter(())
    auswahl = (
        cast(Any, Motion)
        .visible_to(membership)
        .filter(
            organization=organization,
            folder_id__in=ordner,
            visibility="organization",
            status__in=ZITIERBAR,
            deleted_at__isnull=True,
        )
        .exclude(draft_mark=True)
        .only("id", "title", "updated_at", "content_encrypted", "organization_id")
        .order_by("-updated_at")[:MAX_DOKUMENTE]
    )
    return cast("Iterator[Motion]", auswahl.iterator(chunk_size=20))


@dataclass(frozen=True)
class Abschnitt:
    """Ein Abschnitt eines Dokuments: Seite (ab 1, nach Seitenumbrüchen im Editor) und Text."""

    seite: int
    nummer: int
    text: str


def _klartext(html: str) -> str:
    """
    Text einer Seite: Blöcke als Zeilen, ohne Marken (auch eingebettete Bilder mit langen ``data:``-Adressen fallen
    ganz weg), Leerraum verdichtet. Ein Durchlauf von vorn nach hinten, linear in der Länge.
    """
    teile: list[str] = []
    position = 0
    while True:
        start = html.find("<", position)
        if start == -1:
            teile.append(html[position:])
            break
        ende = html.find(">", start + 1)
        if ende == -1:
            teile.append(html[position:])
            break
        teile.append(html[position:start])
        name = html[start + 1 : min(ende, start + 12)].split(maxsplit=1)
        teile.append("\n" if name and name[0].lower().rstrip("/") in _ZEILENENDE else " ")
        position = ende + 1
    zeilen = (" ".join(unescape(zeile).split()) for zeile in "".join(teile).split("\n"))
    return "\n".join(zeile for zeile in zeilen if zeile)


def _stuecke(zeile: str) -> list[str]:
    """Eine lange Zeile in Stücke von höchstens ``ABSCHNITT_ZEICHEN`` Zeichen, an Wortgrenzen."""
    stuecke: list[str] = []
    while len(zeile) > ABSCHNITT_ZEICHEN:
        schnitt = zeile.rfind(" ", 0, ABSCHNITT_ZEICHEN)
        schnitt = schnitt if schnitt > ABSCHNITT_ZEICHEN // 2 else ABSCHNITT_ZEICHEN
        stuecke.append(zeile[:schnitt].strip())
        zeile = zeile[schnitt:].strip()
    return [*stuecke, zeile] if zeile else stuecke


def _ohne_kontakt(text: str) -> str:
    """Kontaktdaten (Muster der Filter des Bürgerportals) durch einen Platzhalter ersetzen."""
    from insight_ai.services.chat_filters import PII_PATTERNS

    for muster, _art in PII_PATTERNS:
        text = muster.sub(ENTFERNT, text)
    return text


def abschnitte(html: str) -> list[Abschnitt]:
    """Abschnitte von höchstens etwa ``ABSCHNITT_ZEICHEN`` Zeichen je Seite, getrennt an Zeilen, ohne Kontaktdaten."""
    ergebnis: list[Abschnitt] = []
    for seite, inhalt in enumerate(_SEITENUMBRUCH.split(html or ""), start=1):
        puffer: list[str] = []
        laenge = 0
        for zeile in (stueck for langes in _klartext(inhalt).split("\n") for stueck in _stuecke(langes)):
            if puffer and laenge + len(zeile) > ABSCHNITT_ZEICHEN:
                ergebnis.append(Abschnitt(seite, len(ergebnis) + 1, _ohne_kontakt("\n".join(puffer))))
                puffer, laenge = [], 0
            puffer.append(zeile)
            laenge += len(zeile)
        if puffer:
            ergebnis.append(Abschnitt(seite, len(ergebnis) + 1, _ohne_kontakt("\n".join(puffer))))
    return ergebnis


def suchwoerter(text: str) -> list[str]:
    """Suchwörter (klein, ohne Füllwörter), auf sechs Zeichen gekürzt (einfache Wortstämme wie im Bürgerportal)."""
    return list(dict.fromkeys(wort[:6] for wort in _WORT.findall(text.lower()) if wort not in STOPWORDS))[:12]


@dataclass(frozen=True)
class Treffer:
    dokument: Motion
    abschnitt: Abschnitt
    punkte: int


@dataclass(frozen=True)
class Bestand:
    """Gelesene Dokumente einer Anfrage mit ihren Abschnitten; ``gekuerzt``: nicht alle Dokumente wurden gelesen."""

    dokumente: tuple[tuple[Motion, tuple[Abschnitt, ...]], ...]
    gekuerzt: bool


def bestand(organization: Any, membership: Any) -> Bestand:
    """Dokumente lesen und zerlegen, höchstens ``MAX_DOKUMENTE`` und ``MAX_ZEICHEN_GESAMT``."""
    gelesen: list[tuple[Motion, tuple[Abschnitt, ...]]] = []
    zeichen = 0
    gekuerzt = False
    for anzahl, dokument in enumerate(dokumente(organization, membership), start=1):
        dokument.organization = organization  # Schlüssel der Organisation ohne weitere Abfrage
        inhalt = str(cast(Any, dokument).get_content_decrypted() or "")
        zeichen += len(inhalt)
        if zeichen > MAX_ZEICHEN_GESAMT:
            gekuerzt = True
            break
        gelesen.append((dokument, tuple(abschnitte(inhalt))))
        gekuerzt = anzahl >= MAX_DOKUMENTE
    return Bestand(tuple(gelesen), gekuerzt)


def suchen(gelesen: Bestand, suchtext: str) -> list[Treffer]:
    """
    Die passendsten Abschnitte: Ein Abschnitt braucht selbst ein Suchwort; mehr verschiedene Suchwörter zählen mehr
    als viele Vorkommen eines Worts, ein Suchwort im Titel des Dokuments gibt etwas dazu.
    """
    woerter = suchwoerter(suchtext)
    if not woerter:
        return []
    treffer: list[Treffer] = []
    for dokument, teile in gelesen.dokumente:
        kopf = dokument.title.lower()
        bonus = 30 * sum(1 for wort in woerter if wort in kopf)
        bewertet = []
        for abschnitt in teile:
            klein = abschnitt.text.lower()
            gefunden = [wort for wort in woerter if wort in klein]
            if not gefunden:
                continue
            punkte = len(gefunden) * 100 + bonus + sum(klein.count(wort) for wort in gefunden)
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
    """
    Werkzeug: passende Abschnitte aus den freigegebenen Dokumenten der Organisation des Kontexts, die die fragende
    Person sieht. Die Dokumente werden je Anfrage einmal gelesen (``ctx.wissen``), weitere Aufrufe suchen darin.
    """
    organisation = getattr(ctx, "organisation", None)
    mitglied = getattr(ctx, "mitgliedschaft", None)
    if organisation is None or mitglied is None:
        raise ToolError("Für Ihre Organisation sind keine eigenen Quellen freigegeben.")
    suchtext = str(args.get("suchtext") or args.get("text") or "").strip()[:200]
    if not suchtext:
        raise ToolError("Bitte Stichworte angeben.")
    gelesen = getattr(ctx, "wissen", None)
    if gelesen is None:
        gelesen = bestand(organisation, mitglied)
        ctx.wissen = gelesen  # type: ignore[attr-defined]
    eintraege = []
    for treffer in suchen(gelesen, suchtext):
        link = adresse(str(getattr(ctx, "org_slug", "")), treffer.dokument, treffer.abschnitt)
        # Titel gekürzt, damit die Seite in der Fundstelle (höchstens 100 Zeichen) stehen bleibt
        titel = f"{treffer.dokument.title[:80]}, S. {treffer.abschnitt.seite}"
        ctx.note(link, titel, ART, detail=True)
        eintraege.append(
            {
                "titel": treffer.dokument.title[:200],
                "seite": treffer.abschnitt.seite,
                "stand": timezone.localtime(treffer.dokument.updated_at).strftime("%d.%m.%Y"),
                "text": treffer.abschnitt.text,
                "link": link,
            }
        )
    hinweise = []
    if not eintraege:
        hinweise.append("In den freigegebenen Dokumenten steht dazu nichts.")
    if gelesen.gekuerzt:
        hinweise.append("Durchsucht wurden nur die zuletzt geänderten Dokumente der freigegebenen Ordner.")
    return {
        "suchtext": suchtext,
        "anzahl": len(eintraege),
        "abschnitte": eintraege,
        **({"hinweis": " ".join(hinweise)} if hinweise else {}),
    }
