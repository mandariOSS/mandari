# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abschnitte aus dem RIS-Bestand bauen, schreiben und einbetten (Issue #1694).

Grundlage ist dasselbe Suchdokument wie für den Suchindex (``insight_core.services.search_projection``): Was dort
nicht in den Index gehört (gelöscht, zurückgenommen, Datei ohne erkannten Text oder nicht mehr abrufbar, Angaben zu
Privatpersonen im Vorgang), bekommt auch keine Abschnitte, und vorhandene werden gelöscht.

* **Vorgang:** ein Abschnitt aus Art, Aktenzeichen, Titel und beratenden Gremien.
* **Sitzung:** ein Abschnitt aus Name, Datum, Gremien und Ort.
* **Tagesordnungspunkt:** je öffentlichem Punkt ein Abschnitt aus Nummer und Name, der Kopfzeile seiner Sitzung (Name,
  Datum, Gremien) und den Vorlagen, die unter ihm beraten werden (Aktenzeichen, Titel). ``vorgang_id`` ist die erste
  dieser Vorlagen, ``sitzung_id`` die Sitzung. Nichtöffentliche Punkte bekommen keinen
  (``search_projection.iter_agenda_items``).
* **Datei:** der Text der Texterkennung vollständig in Abschnitten (``abschnitte.zerlege``), jeder mit einer Kopfzeile
  (Aktenzeichen und Titel des Vorgangs bzw. Sitzung, Name der Datei), ohne die Standardtexte der Kommune (#1824). ``anfang``/``ende`` zeigen in den Text der Datei
  im Bestand, damit Fundstellen und KI-Antworten den Abschnitt ohne zweite Kopie lesen können.

Schreiben vergleicht Prüfsummen: Unveränderte Abschnitte behalten ihren Vektor, geänderte und neue warten auf eine
Einbettung (``modell`` leer). ``einbetten`` holt die Vektoren in Stapeln beim Dienst und schreibt sie.
"""

from __future__ import annotations

import heapq
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from itertools import batched
from typing import Any, Final

from django.conf import settings
from django.db import connection, transaction

from insight_search import standardtexte
from insight_search.models import Abschnitt

from . import abschnitte, speicher
from .einbettung import Einbettungsdienst

#: Suchindex → Art der Abschnitte
ART_JE_INDEX: Final[Mapping[str, str]] = {
    "papers": Abschnitt.Art.VORGANG,
    "meetings": Abschnitt.Art.SITZUNG,
    "tops": Abschnitt.Art.TOP,
    "files": Abschnitt.Art.DATEI,
}
#: Höchstens so viele Vorlagen nennt der Abschnitt eines Tagesordnungspunkts
VORLAGEN_JE_TOP: Final = 3
#: So viele ausstehende Abschnitte sammeln, bevor eingebettet wird
EINBETTEN_AB: Final = 64


@dataclass(frozen=True)
class Quelle:
    """Ein Objekt mit seinen Abschnitten: (Nummer, Anfang, Ende, eingebetteter Text)."""

    art: str
    objekt_id: uuid.UUID
    body_id: uuid.UUID | None = None
    vorgang_id: uuid.UUID | None = None
    sitzung_id: uuid.UUID | None = None
    datum: date | None = None
    teile: list[tuple[int, int, int, str]] = field(default_factory=list)


@dataclass
class Bilanz:
    """Was ein Lauf getan hat (für Protokoll, Status und Tests)."""

    objekte: int = 0
    geschrieben: int = 0
    unveraendert: int = 0
    geloescht: int = 0
    eingebettet: int = 0

    def als_dict(self) -> dict[str, int]:
        return dict(self.__dict__)

    def addiere(self, andere: Bilanz) -> None:
        for feld, wert in andere.als_dict().items():
            setattr(self, feld, getattr(self, feld) + wert)


def _uuid(wert: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(wert)) if wert else None
    except (TypeError, ValueError):
        return None


def _datum(wert: Any) -> date | None:
    if not wert:
        return None
    try:
        return date.fromisoformat(str(wert)[:10])
    except ValueError:
        return None


def _liste(werte: Any) -> str:
    return ", ".join(str(w) for w in (werte or []) if w)


def _sitzungskopf(name: Any, datum: date | None, gremien: Any, ort: Any = None) -> str:
    """Kopfzeile einer Sitzung: Name, Datum, Gremien und Ort (bei Tagesordnungspunkten ohne Ort)."""
    teile = [f"Sitzung: {name or ''}"]
    if datum:
        teile.append(f"am {datum:%d.%m.%Y}")
    if _liste(gremien):
        teile.append(f"({_liste(gremien)})")
    if ort:
        teile.append(f"Ort: {ort}")
    return abschnitte.bereinige(" ".join(teile))


def _top_text(dokument: Mapping[str, Any]) -> str:
    """Nummer und Name eines Tagesordnungspunkts und seine Vorlagen (Aktenzeichen, Titel), höchstens ein Abschnitt."""
    nummer = str(dokument.get("number") or "").strip()
    name = str(dokument.get("name") or "").strip()
    zeilen = [f"TOP {nummer} {name}" if nummer else name]
    for vorlage in list(dokument.get("papers") or [])[:VORLAGEN_JE_TOP]:
        zeilen.append(f"Vorlage {vorlage.get('reference') or ''}: {vorlage.get('name') or ''}")
    return abschnitte.bereinige(" · ".join(zeilen))[: abschnitte.HOECHSTENS]


def quelle(index: str, kennung: uuid.UUID, dokument: Mapping[str, Any] | None, rohtext: str | None = None) -> Quelle:
    """Abschnitte eines Objekts aus seinem Suchdokument; ohne Dokument keine (vorhandene werden gelöscht)."""
    art = ART_JE_INDEX[index]
    if dokument is None:
        return Quelle(art=art, objekt_id=kennung)
    body_id = _uuid(dokument.get("body_id"))
    if index == "papers":
        kopf = " ".join(
            teil
            for teil in (str(dokument.get("paper_type") or "Vorgang"), str(dokument.get("reference") or ""))
            if teil
        )
        text = f"{kopf}: {dokument.get('name') or ''}".strip()
        gremien = _liste(dokument.get("organization_names"))
        if gremien:
            text += f"\nBeraten in: {gremien}"
        return Quelle(
            art=art,
            objekt_id=kennung,
            body_id=body_id,
            vorgang_id=kennung,
            datum=_datum(dokument.get("date")),
            teile=[(0, 0, 0, abschnitte.bereinige(text))],
        )
    if index == "meetings":
        datum = _datum(dokument.get("start"))
        kopf = _sitzungskopf(
            dokument.get("name"), datum, dokument.get("organization_names"), dokument.get("location_name")
        )
        return Quelle(
            art=art, objekt_id=kennung, body_id=body_id, sitzung_id=kennung, datum=datum, teile=[(0, 0, 0, kopf)]
        )
    if index == "tops":
        datum = _datum(dokument.get("start"))
        kopf = _sitzungskopf(dokument.get("meeting_name"), datum, dokument.get("organization_names"))
        vorlagen = list(dokument.get("papers") or [])
        return Quelle(
            art=art,
            objekt_id=kennung,
            body_id=body_id,
            vorgang_id=_uuid(vorlagen[0].get("id")) if vorlagen else None,
            sitzung_id=_uuid(dokument.get("meeting_id")),
            datum=datum,
            teile=[(0, 0, 0, abschnitte.einbettungstext(kopf, _top_text(dokument)))],
        )
    # Dateien: Ohne Text (auch wenn der Vorgang Angaben zu Privatpersonen nennt) keine Abschnitte
    if not rohtext or not dokument.get("text_content"):
        return Quelle(art=art, objekt_id=kennung)
    name = str(dokument.get("name") or dokument.get("file_name") or "Dokument")
    if dokument.get("paper_name") or dokument.get("paper_reference"):
        kopf = f"{dokument.get('paper_reference') or ''}: {dokument.get('paper_name') or ''} – {name}"
    elif dokument.get("meeting_name"):
        kopf = f"Sitzung {dokument['meeting_name']} {str(dokument.get('meeting_date') or '')[:10]} – {name}"
    else:
        kopf = name
    return Quelle(
        art=art,
        objekt_id=kennung,
        body_id=body_id,
        vorgang_id=_uuid(dokument.get("paper_id")),
        sitzung_id=_uuid(dokument.get("meeting_id")),
        datum=_datum(dokument.get("meeting_date")),
        # Formularzeilen der Kommune (Issue #1824) als Leerzeichen: nicht im Vektor, ``anfang``/``ende`` bleiben gültig
        teile=[
            (teil.nummer, teil.anfang, teil.ende, abschnitte.einbettungstext(kopf, teil.text))
            for teil in abschnitte.zerlege(standardtexte.maskieren(body_id, rohtext))
        ],
    )


def schreiben(q: Quelle, bilanz: Bilanz) -> list[tuple[int, str]]:
    """
    Abschnitte eines Objekts abgleichen; gibt die zurück, die auf eine Einbettung warten (Kennung, Text).

    Unveränderte Abschnitte (gleiche Prüfsumme, Vektor des aktuellen Modells) bleiben, wie sie sind; nur ihre Angaben
    (Kommune, Vorgang, Datum) werden nachgezogen. Abschnitte, die es nicht mehr gibt, werden gelöscht.
    """
    modell = str(settings.VEKTOR_MODELL)
    offen: list[tuple[int, str]] = []
    angaben = {
        "body_id": q.body_id,
        "vorgang_id": q.vorgang_id,
        "sitzung_id": q.sitzung_id,
        "datum": q.datum,
    }
    with transaction.atomic():
        if connection.vendor == "postgresql":
            # Je Objekt nur ein Abgleich zugleich (Abonnement und Befehl, zwei Worker nach abgelaufener Lease)
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"suche_abschnitt:{q.art}:{q.objekt_id}"]
                )
        vorhanden = {
            a.nummer: a for a in Abschnitt.objects.select_for_update().filter(art=q.art, objekt_id=q.objekt_id)
        }
        neu: list[tuple[Abschnitt, str]] = []
        for nummer, anfang, ende, text in q.teile:
            summe = abschnitte.pruefsumme(modell, text)
            alt = vorhanden.pop(nummer, None)
            if alt is None:
                neu.append(
                    (
                        Abschnitt(
                            art=q.art,
                            objekt_id=q.objekt_id,
                            nummer=nummer,
                            anfang=anfang,
                            ende=ende,
                            pruefsumme=summe,
                            modell="",
                            **angaben,
                        ),
                        text,
                    )
                )
                continue
            felder: dict[str, Any] = {
                name: wert
                for name, wert in {**angaben, "anfang": anfang, "ende": ende}.items()
                if getattr(alt, name) != wert
            }
            if bytes(alt.pruefsumme) != summe:
                felder.update(pruefsumme=summe, modell="")
            if felder:
                Abschnitt.objects.filter(pk=alt.pk).update(**felder)
                bilanz.geschrieben += 1
            else:
                bilanz.unveraendert += 1
            if felder.get("modell", alt.modell) != modell:
                offen.append((alt.pk, text))
        if neu:
            angelegt = Abschnitt.objects.bulk_create([abschnitt for abschnitt, _ in neu])
            offen.extend((abschnitt.pk, text) for abschnitt, (_, text) in zip(angelegt, neu, strict=True))
            bilanz.geschrieben += len(neu)
        if vorhanden:
            Abschnitt.objects.filter(pk__in=[a.pk for a in vorhanden.values()]).delete()
            bilanz.geloescht += len(vorhanden)
    bilanz.objekte += 1
    return offen


def einbetten(
    offen: list[tuple[int, str]],
    dienst: Einbettungsdienst,
    bilanz: Bilanz,
    lebenszeichen: Callable[[], None] | None = None,
) -> None:
    """
    Vektoren für ausstehende Abschnitte holen und schreiben, in Stapeln zu ``EINBETTEN_AB`` mit Lebenszeichen danach:
    Eine große Datei hat Tausende Abschnitte. Wirft ``EinbettungNichtVerfuegbarError`` bzw.
    ``EinbettungAbgelehntError``; schon geschriebene Stapel bleiben.
    """
    modell = str(settings.VEKTOR_MODELL)
    for start in range(0, len(offen), EINBETTEN_AB):
        stapel = offen[start : start + EINBETTEN_AB]
        vektoren = dienst.einbetten([text for _, text in stapel])
        bilanz.eingebettet += speicher.setze_vektoren(
            ((kennung, vektor) for (kennung, _), vektor in zip(stapel, vektoren, strict=True)),
            modell,
            # Nur wo der Abschnitt noch diesen Text hat: Während des Aufrufs (mit Wartezeiten Minuten) kann ein anderer
            # Lauf ihn neu abgeglichen und eingebettet haben
            pruefsummen={kennung: abschnitte.pruefsumme(modell, text) for kennung, text in stapel},
        )
        if lebenszeichen is not None:
            lebenszeichen()


def abgleichen(
    index: str,
    eintraege: Iterable[tuple[uuid.UUID, Mapping[str, Any] | None, str | None]],
    bilanz: Bilanz,
    *,
    lebenszeichen: Callable[[], None] | None = None,
) -> list[tuple[int, str]]:
    """Abschnitte für ``(Kennung, Dokument, Rohtext)`` schreiben und löschen; gibt die ausstehenden zurück."""
    offen: list[tuple[int, str]] = []
    for nummer, (kennung, dokument, rohtext) in enumerate(eintraege, start=1):
        offen.extend(schreiben(quelle(index, kennung, dokument, rohtext), bilanz))
        if lebenszeichen is not None and nummer % 20 == 0:
            lebenszeichen()
    return offen


def aktualisieren(
    index: str,
    eintraege: Iterable[tuple[uuid.UUID, Mapping[str, Any] | None, str | None]],
    dienst: Einbettungsdienst | None,
    *,
    lebenszeichen: Callable[[], None] | None = None,
) -> Bilanz:
    """
    Erst alle Abschnitte abgleichen (``abgleichen``), dann, wenn ``dienst`` angegeben ist, einbetten. Scheitert das
    Einbetten, sind Löschungen und neue Angaben schon geschrieben; offen bleiben nur Vektoren.

    Ohne Dienst bleiben neue und geänderte Abschnitte ausstehend (Erstbefüllung in zwei Schritten:
    ``vektorindex aufbauen`` schreibt, ``vektorindex einbetten`` bettet ein).
    """
    bilanz = Bilanz()
    offen = abgleichen(index, eintraege, bilanz, lebenszeichen=lebenszeichen)
    if dienst is not None:
        einbetten(offen, dienst, bilanz, lebenszeichen)
    return bilanz


def ausstehende_objekte(hoechstens: int = 0) -> list[tuple[str, uuid.UUID]]:
    """Öffentliche Objekte mit Abschnitten ohne Vektor des aktuellen Modells, ``(Suchindex, Kennung)``."""
    index_je_art = {art: index for index, art in ART_JE_INDEX.items()}
    abfrage = (
        Abschnitt.objects.filter(modell="", sichtbarkeit=Abschnitt.Sichtbarkeit.OEFFENTLICH)
        .values_list("art", "objekt_id")
        .distinct()
        .order_by("art", "objekt_id")
    )
    if hoechstens:
        abfrage = abfrage[:hoechstens]
    return [(index_je_art[art], kennung) for art, kennung in abfrage if art in index_je_art]


def nachholen(dienst: Einbettungsdienst, hoechstens: int = 200) -> Bilanz:
    """Ausstehende Abschnitte von höchstens ``hoechstens`` Objekten einbetten (Zeitplan ``vektorindex_nachholen``)."""
    gesamt = Bilanz()
    objekte = ausstehende_objekte(hoechstens)
    for index in ART_JE_INDEX:
        kennungen = [kennung for i, kennung in objekte if i == index]
        if kennungen:
            teil = aktualisieren(index, quellen(index, kennungen), dienst)
            gesamt.addiere(teil)
    return gesamt


def quellen(
    index: str, kennungen: Iterable[uuid.UUID]
) -> Iterator[tuple[uuid.UUID, dict[str, Any] | None, str | None]]:
    """``(Kennung, Dokument oder None, Rohtext)`` aus dem Bestand (Rohtext nur bei Dateien)."""
    from insight_core.services.search_projection import iter_agenda_items, iter_documents, iter_files_with_text

    if index == "files":
        yield from iter_files_with_text(kennungen)
        return
    dokumente = iter_agenda_items(kennungen) if index == "tops" else iter_documents(index, kennungen)
    for kennung, dokument in dokumente:
        yield kennung, dokument, None


def objekte_mit_vorgang(index: str, vorgaenge: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """
    Objekte eines Index, deren gespeicherte Abschnitte einen der ``vorgaenge`` nennen (``vorgang_id``), auch wenn der
    Bestand die Verbindung nicht mehr kennt: Fällt eine Beratung weg, verliert der Punkt so seine Vorlage.
    """
    ergebnis: set[uuid.UUID] = set()
    for block in batched(dict.fromkeys(vorgaenge), 500):
        ergebnis.update(
            Abschnitt.objects.filter(art=ART_JE_INDEX[index], vorgang_id__in=block)
            .values_list("objekt_id", flat=True)
            .distinct()
        )
    return ergebnis


def _vereinigt(*folgen: Iterable[uuid.UUID]) -> Iterator[uuid.UUID]:
    """Nach Kennung sortierte Folgen zusammenführen, jede Kennung einmal."""
    letzte: uuid.UUID | None = None
    for kennung in heapq.merge(*folgen):
        if kennung != letzte:
            yield kennung
            letzte = kennung


def kennungen_fuer_aufbau(index: str, body_ids: Iterable[uuid.UUID] = ()) -> Iterator[uuid.UUID]:
    """
    Kennungen aller Objekte mit Abschnitten in einem Index für ``vektorindex aufbauen``, nach Kennung.

    Bei Tagesordnungspunkten dazu die Punkte, die noch Abschnitte haben, aber keinen mehr bekommen (nichtöffentlich,
    gelöscht oder ohne Namen, ohne dass ein Ereignis ankam): ``quellen`` liefert für sie kein Dokument, ihre Abschnitte
    verschwinden.
    """
    from insight_core.services.search_projection import full_build_agenda_item_ids, full_build_ids

    kommunen = list(body_ids)
    if index != "tops":
        yield from full_build_ids(index, kommunen)
        return
    vorhandene = Abschnitt.objects.filter(art=ART_JE_INDEX[index])
    if kommunen:
        vorhandene = vorhandene.filter(body_id__in=kommunen)
    yield from _vereinigt(
        full_build_agenda_item_ids(kommunen),
        vorhandene.order_by("objekt_id").values_list("objekt_id", flat=True).distinct().iterator(chunk_size=2000),
    )
