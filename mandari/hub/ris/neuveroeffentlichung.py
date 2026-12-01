# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Derselbe Tagesordnungspunkt, dieselbe Vorlage, Sitzung oder Datei nach einer Neuveröffentlichung (Issues #547, #868).

Die kanonische Kennung (``uuid5`` der Quell-Adresse, ADR ``docs/adr/20260929-kanonisches-modell.md``) bleibt
gleich, solange die Quelle ihre Adressen hält. Nicht jede Quelle tut das. Beobachtet im Bestand:

- **Löschmarkierung und Neuanlage:** Die Quelle meldet den alten Punkt als gelöscht und veröffentlicht ihn unter
  neuer Adresse (eigenes Session-RIS: Punkt entfernt und wieder eingefügt).
- **Neue Adressen ohne Löschmeldung:** Die Sitzung listet den Punkt unter neuer Adresse; der alte steht noch im
  Bestand, kommt in der Tagesordnung der Quelle aber nicht mehr vor.
- **Umnummerierung bei Quellen mit Nummer in der Adresse** (Abruf aus Sitzungsseiten): Die Zeile von TOP 5 trägt
  nach einer Einfügung den Inhalt des früheren TOP 4. Die Kennung bleibt, der fachliche Punkt wechselt.
- **Ganze Sitzung gelöscht und neu angelegt** (#868), etwa im eigenen Session-RIS: Die Sitzung bekommt eine neue
  Kennung, ihre Punkte ebenso. Ein Umzug der Quelle auf eine neue Adresse ändert die Kennungen seit #733 nicht mehr.
- **Dateien** (#868) tragen die Adresse ihrer Quelle; eine neue Fassung ist eine neue Datei. Dieselbe Datei unter
  neuer Kennung erkennt nur derselbe Inhalt (SHA-256 der abgerufenen Datei).

Dieses Modul beschreibt einen Punkt, eine Vorlage, eine Sitzung bzw. eine Datei fachlich (``TopKennung``,
``VorlagenKennung``, ``SitzungsKennung``, ``DateiKennung``) und entscheidet, wo ein früher beschriebenes Objekt heute
steht (``top_zuordnen``, ``vorlage_zuordnen``, ``sitzung_zuordnen``, ``datei_zuordnen``). Es liest nur den
RIS-Bestand; was an den Objekten hängt (Notizen, Positionen), verschiebt das jeweilige Fachmodul selbst.

Regeln, im Zweifel keine Zuordnung:

- Ein Punkt bleibt derselbe, wenn er dieselbe Vorlage berät (Kennung oder Drucksachennummer). Ohne Vorlage zählt
  der Name; öffentlich/nichtöffentlich muss in beiden Fällen gleich sein. Leichte Korrekturen des Namens erkennt
  nur der Punkt selbst.
- Berät die Sitzung dieselbe Vorlage an mehreren Punkten (Einbringung und Beschluss), hält die Kennung diese
  **Geschwister** beim Bestätigen fest. Ein Geschwister ist nie der Nachfolger, und über die Vorlage zählt dann nur
  ein Punkt mit ähnlichem Namen. Ist unbekannt, ob es Geschwister gab (Kennung eines Punkts, der beim Erfassen schon
  nicht mehr auf der Tagesordnung stand, etwa beim ersten Abgleich nach dem Einschalten), gilt das ebenso, und
  Nachfolger ist nur ein Punkt unter derselben Nummer: Ein gleichnamiger Punkt derselben Vorlage unter anderer
  Nummer könnte ein Geschwister gewesen sein.
- Ein Nachfolger kommt nur aus derselben Sitzung und muss eindeutig sein; mehrere Treffer grenzen Name und Nummer
  ein, sonst ``mehrdeutig``.
- Eine Vorlage hat einen Nachfolger nur, wenn sie gelöscht ist und genau eine andere Vorlage derselben Kommune
  dieselbe Drucksachennummer und einen ähnlichen Namen trägt.
- Eine Sitzung hat einen Nachfolger nur, wenn sie gelöscht ist und genau eine andere Sitzung derselben Kommune am
  selben Tag mit denselben Gremien denselben Beginn oder einen ähnlichen Namen hat (ohne Gremien: beides). Die
  Punkte einer gelöschten Sitzung stehen nicht mehr auf der Tagesordnung; ihre Nachfolger kommen aus der neuen
  Sitzung (``nachfolgende_sitzung``), nach denselben Regeln wie innerhalb einer Sitzung.
- Eine Datei hat einen Nachfolger nur, wenn sie gelöscht ist und genau eine andere Datei derselben Kommune denselben
  Inhalt hat.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher
from typing import Any

from django.db.models import Max
from django.db.models.fields.json import KeyTransform
from django.utils import timezone

from hub.ris.selectors import consultation_agenda_item_in_source
from insight_core.models import OParlAgendaItem, OParlConsultation, OParlFile, OParlMeeting, OParlPaper

#: Ergebnisse einer Zuordnung
BESTAETIGT = "bestaetigt"  # das Objekt ist weiterhin derselbe fachliche Punkt bzw. dieselbe Vorlage
NACHFOLGER = "nachfolger"  # ein anderes Objekt ist jetzt dieser Punkt bzw. diese Vorlage
ABWEICHEND = "abweichend"  # das Objekt steht noch, ist aber ein anderer Punkt; kein Nachfolger
ENTFALLEN = "entfallen"  # das Objekt ist gelöscht oder nicht mehr auf der Tagesordnung; kein Nachfolger
MEHRDEUTIG = "mehrdeutig"  # mehrere mögliche Nachfolger

#: Ab dieser Ähnlichkeit gilt ein geänderter Name desselben Punkts als Korrektur (Tippfehler, Ergänzung).
AEHNLICH_AB = 0.8
#: Länge des gespeicherten Titels (Anzeige „früherer Stand“)
TITEL_LAENGE = 300


def name_key(text: str | None) -> str:
    """Name zum Vergleichen: Unicode-normalisiert, ohne Groß/klein, Satzzeichen und doppelte Leerzeichen."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return " ".join(re.findall(r"\w+", text))


def reference_key(text: str | None) -> str:
    """Drucksachennummer zum Vergleichen: ohne Leerraum und Groß/klein, Trennzeichen bleiben („1/23“ ≠ „12/3“)."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or "").casefold())


def _titel(text: str | None) -> str:
    return " ".join((text or "").split())[:TITEL_LAENGE]


def _uuid(value: object) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


# =============================================================================
# Tagesordnungspunkte
# =============================================================================


@dataclass(frozen=True)
class TopKennung:
    """Fachliche Beschreibung eines Tagesordnungspunkts, unabhängig von seiner Kennung in der Quelle."""

    meeting: str
    number: str = ""
    name: str = ""
    title: str = ""
    public: bool = True
    papers: tuple[str, ...] = ()
    references: tuple[str, ...] = ()
    #: andere Punkte der Sitzung, die beim Bestätigen derselbe Punkt nach ``gleicher_top`` waren:
    #: ``((Kennung, Name), …)``; ``None``: unbekannt (der Punkt stand beim Erfassen nicht auf der Tagesordnung)
    geschwister: tuple[tuple[str, str], ...] | None = None

    @property
    def mit_vorlage(self) -> bool:
        return bool(self.papers or self.references)

    def as_dict(self) -> dict[str, Any]:
        return {
            "meeting": self.meeting,
            "number": self.number,
            "name": self.name,
            "title": self.title,
            "public": self.public,
            "papers": list(self.papers),
            "references": list(self.references),
            "geschwister": None if self.geschwister is None else [list(g) for g in self.geschwister],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> TopKennung | None:
        """Aus gespeicherter Form; ``None`` ohne Sitzung (noch nicht erfasst)."""
        if not data or not data.get("meeting"):
            return None
        return cls(
            meeting=str(data["meeting"]),
            number=str(data.get("number") or ""),
            name=str(data.get("name") or ""),
            title=str(data.get("title") or ""),
            public=bool(data.get("public", True)),
            papers=tuple(sorted({str(p) for p in data.get("papers") or ()})),
            references=tuple(sorted({str(r) for r in data.get("references") or () if r})),
            geschwister=_geschwister_lesen(data.get("geschwister")),
        )

    def mit_vorlagen_von(self, frueher: TopKennung) -> TopKennung:
        """Behält die Vorlagen einer früheren Beschreibung, solange die Quelle (noch) keine Beratung liefert."""
        if self.mit_vorlage or not frueher.mit_vorlage:
            return self
        return replace(self, papers=frueher.papers, references=frueher.references)


def _geschwister_lesen(value: Any) -> tuple[tuple[str, str], ...] | None:
    if not isinstance(value, list):
        return None
    paare = set()
    for eintrag in value:
        if isinstance(eintrag, list | tuple) and len(eintrag) == 2:
            paare.add((str(eintrag[0]), str(eintrag[1])))
    return tuple(sorted(paare))


@dataclass(frozen=True)
class TopStand:
    """Ein Tagesordnungspunkt einer Sitzung, wie er heute im Bestand steht."""

    id: uuid.UUID
    kennung: TopKennung
    #: nicht gelöscht und – sofern die Quelle ihre Tagesordnung mitliefert – darin enthalten
    auf_tagesordnung: bool
    geloescht: bool


def _vorlagen_je_top(external_ids: Iterable[str]) -> dict[str, list[tuple[str, str]]]:
    """Beratene Vorlagen je Tagesordnungspunkt (Adresse): ``[(Kennung, Drucksachennummer), …]``."""
    result: dict[str, list[tuple[str, str]]] = {}
    ids = [e for e in external_ids if e]
    if not ids:
        return result
    rows = (
        OParlConsultation.objects.filter(agenda_item_external_id__in=ids, paper__isnull=False, deleted=False)
        .filter(consultation_agenda_item_in_source())
        .values_list("agenda_item_external_id", "paper_id", "paper__reference")
    )
    for external_id, paper_id, reference in rows:
        if external_id:
            result.setdefault(external_id, []).append((str(paper_id), reference_key(reference)))
    return result


def _kennung(row: Mapping[str, Any], vorlagen: list[tuple[str, str]]) -> TopKennung:
    return TopKennung(
        meeting=str(row["meeting_id"]),
        number=(row["number"] or "").strip(),
        name=name_key(row["name"]),
        title=_titel(row["name"]),
        public=row["public"] is not False,
        papers=tuple(sorted({paper for paper, _ in vorlagen})),
        references=tuple(sorted({ref for _, ref in vorlagen if ref})),
    )


_TOP_FELDER = ("id", "external_id", "meeting_id", "number", "name", "public", "deleted")


#: Sitzungen je Lesevorgang
SITZUNGEN_JE_ABFRAGE = 50


def top_kennungen(agenda_item_ids: Iterable[object]) -> dict[uuid.UUID, TopKennung]:
    """
    Heutige Beschreibung der Tagesordnungspunkte samt Geschwistern (``bestaetigte_kennung``); fehlende Kennungen
    fehlen im Ergebnis.
    """
    ids = {pk for pk in (_uuid(v) for v in agenda_item_ids) if pk}
    if not ids:
        return {}
    sitzung_je_punkt = dict(OParlAgendaItem.objects.filter(pk__in=ids).values_list("id", "meeting_id"))
    sitzungen = sorted(set(sitzung_je_punkt.values()), key=str)
    result: dict[uuid.UUID, TopKennung] = {}
    for start in range(0, len(sitzungen), SITZUNGEN_JE_ABFRAGE):
        for staende in tagesordnungen(sitzungen[start : start + SITZUNGEN_JE_ABFRAGE]).values():
            for stand in staende:
                if stand.id in sitzung_je_punkt:
                    result[stand.id] = bestaetigte_kennung(stand, staende)
    return result


def _adressen_der_tagesordnung(value: Any) -> frozenset[str] | None:
    """Adressen der Punkte, die die Quelle in der Sitzung listet; ``None``, wenn sie keine Liste mitliefert."""
    if not isinstance(value, list):
        return None
    ids = set()
    for entry in value:
        address = entry.get("id") if isinstance(entry, dict) else entry
        if isinstance(address, str) and address:
            ids.add(address)
    return frozenset(ids) or None


def tagesordnungen(meeting_ids: Iterable[object]) -> dict[uuid.UUID, list[TopStand]]:
    """
    Alle Punkte der Sitzungen (auch gelöschte) mit ihrer heutigen Beschreibung.

    Ein Punkt steht nicht mehr auf der Tagesordnung, wenn er oder seine Sitzung gelöscht ist (#868) oder die Quelle
    in der Sitzung eine Liste liefert, die ihn nicht enthält. Die Liste zählt nur, wenn sie mindestens einen Punkt
    des Bestands enthält – nach einem Umzug der Quelle mit neuer Adressform passt sie sonst zu keinem Punkt.
    """
    ids = [pk for pk in (_uuid(v) for v in meeting_ids) if pk]
    if not ids:
        return {}
    sitzungen_der_punkte = list(
        OParlMeeting.objects.filter(pk__in=ids)
        .annotate(_tagesordnung=KeyTransform("agendaItem", "raw_json"))
        .values_list("id", "_tagesordnung", "deleted")
    )
    listen = {pk: liste for pk, liste, _ in sitzungen_der_punkte}
    geloeschte_sitzungen = {pk for pk, _, geloescht in sitzungen_der_punkte if geloescht}
    rows = list(OParlAgendaItem.objects.filter(meeting_id__in=ids).values(*_TOP_FELDER))
    vorlagen = _vorlagen_je_top(row["external_id"] for row in rows)

    adressen: dict[uuid.UUID, frozenset[str] | None] = {}
    for meeting_id in ids:
        liste = _adressen_der_tagesordnung(listen.get(meeting_id))
        eigene = {row["external_id"] for row in rows if row["meeting_id"] == meeting_id}
        adressen[meeting_id] = liste if liste and liste & eigene else None

    result: dict[uuid.UUID, list[TopStand]] = {pk: [] for pk in ids}
    for row in rows:
        liste = adressen.get(row["meeting_id"])
        geloescht = bool(row["deleted"])
        steht = not geloescht and row["meeting_id"] not in geloeschte_sitzungen
        auf_tagesordnung = steht and (liste is None or row["external_id"] in liste)
        result[row["meeting_id"]].append(
            TopStand(
                id=row["id"],
                kennung=_kennung(row, vorlagen.get(row["external_id"], [])),
                auf_tagesordnung=auf_tagesordnung,
                geloescht=geloescht,
            )
        )
    return result


@dataclass(frozen=True)
class Sitzungslage:
    """Welche Sitzungen seit ihrer letzten Prüfung geändert sind (``sitzungen_pruefen``)."""

    #: geändert und seitdem ruhig: jetzt prüfen
    geaendert: frozenset[uuid.UUID]
    #: seit dem Zeitpunkt unverändert: was damals galt, gilt noch
    unveraendert: frozenset[uuid.UUID]


def sitzungen_pruefen(seit: Mapping[Any, datetime | None], *, ruhig_seit: datetime | None = None) -> Sitzungslage:
    """
    Sitzungen, an denen sich seit dem jeweiligen Zeitpunkt etwas geändert hat (Sitzung oder einer ihrer Punkte),
    und solche, an denen sich nichts geändert hat.

    ``None`` als Zeitpunkt: noch nie geprüft. Mit ``ruhig_seit`` fallen Sitzungen weg, die sich danach noch
    geändert haben – ein Abgleich mitten im Abruf einer Tagesordnung sähe einen halben Stand. Sie stehen in keiner
    der beiden Mengen, ebenso Sitzungen, die es nicht mehr gibt.
    """
    zeitpunkte = {pk: since for pk, since in ((_uuid(k), v) for k, v in seit.items()) if pk}
    if not zeitpunkte:
        return Sitzungslage(frozenset(), frozenset())
    ids = list(zeitpunkte)
    sitzung = dict(OParlMeeting.objects.filter(pk__in=ids).values_list("id", "updated_at"))
    punkte = dict(
        OParlAgendaItem.objects.filter(meeting_id__in=ids)
        .values("meeting_id")
        .annotate(zuletzt=Max("updated_at"))
        .values_list("meeting_id", "zuletzt")
    )
    geaendert, unveraendert = set(), set()
    for pk, since in zeitpunkte.items():
        if pk not in sitzung:
            continue
        stempel = [s for s in (sitzung.get(pk), punkte.get(pk)) if s is not None]
        zuletzt = max(stempel) if stempel else None
        if since is not None and (zuletzt is None or zuletzt <= since):
            unveraendert.add(pk)
        elif ruhig_seit is None or zuletzt is None or zuletzt <= ruhig_seit:
            geaendert.add(pk)
    return Sitzungslage(frozenset(geaendert), frozenset(unveraendert))


@dataclass(frozen=True)
class Zuordnung:
    """Ergebnis einer Zuordnung: ``ergebnis``, ggf. das Zielobjekt und dessen heutige Beschreibung."""

    ergebnis: str
    ziel: uuid.UUID | None = None
    kennung: Any = None


def _gleich_ueber_vorlage(anker: TopKennung, kennung: TopKennung) -> bool | None:
    """Dieselbe Vorlage? ``None``, wenn eine Seite keine Vorlage hat (dann entscheidet der Name)."""
    if not anker.mit_vorlage or not kennung.mit_vorlage:
        return None
    return bool(set(anker.papers) & set(kennung.papers)) or bool(set(anker.references) & set(kennung.references))


def _aehnlich(a: str, b: str) -> bool:
    """Gleicher oder leicht geänderter Name (Tippfehler, Ergänzung); leere Namen sind nie ähnlich."""
    return bool(a) and bool(b) and (a == b or SequenceMatcher(None, a, b).ratio() >= AEHNLICH_AB)


def gleicher_top(anker: TopKennung, kennung: TopKennung) -> bool:
    """Grundregel: dieselbe Vorlage, sonst derselbe Name; öffentlich/nichtöffentlich jeweils gleich."""
    if anker.public != kennung.public:
        return False
    ueber_vorlage = _gleich_ueber_vorlage(anker, kennung)
    if ueber_vorlage is not None:
        return ueber_vorlage
    return bool(anker.name) and anker.name == kennung.name


def _derselbe_punkt(anker: TopKennung, kennung: TopKennung) -> bool:
    """
    ``gleicher_top`` mit Rücksicht auf Geschwister: Stand dieselbe Vorlage beim Bestätigen an mehreren Punkten
    (oder ist das unbekannt), genügt die Vorlage nicht – der Name muss ähnlich sein und darf nicht der eines
    Geschwisters sein.
    """
    if not gleicher_top(anker, kennung):
        return False
    if _gleich_ueber_vorlage(anker, kennung) is None or anker.geschwister == ():
        return True
    andere = {name for _, name in anker.geschwister or ()} - {anker.name}
    return kennung.name not in andere and _aehnlich(anker.name, kennung.name)


def _ist_geschwister(anker: TopKennung, stand: TopStand) -> bool:
    """Der Punkt stand beim Bestätigen schon als eigener Punkt neben dem Anker (gleiche Zeile, gleicher Name)."""
    return (str(stand.id), stand.kennung.name) in set(anker.geschwister or ())


def _kann_nachfolger_sein(anker: TopKennung, stand: TopStand) -> bool:
    """
    Ein anderer Punkt der Sitzung kommt als Nachfolger in Frage: auf der Tagesordnung, kein Geschwister und derselbe
    Punkt. Sind die Geschwister unbekannt, nur unter derselben Nummer – sonst könnte etwa der Beschluss neben der
    abgesetzten Einbringung derselben Vorlage (beide mit dem Titel der Vorlage) als Nachfolger gelten.
    """
    if not stand.auf_tagesordnung or _ist_geschwister(anker, stand):
        return False
    if anker.geschwister is None and reference_key(stand.kennung.number) != reference_key(anker.number):
        return False
    return _derselbe_punkt(anker, stand.kennung)


def _korrigiert(anker: TopKennung, kennung: TopKennung) -> bool:
    """Leicht geänderter Name desselben Punkts (gilt nur für den Punkt selbst, nicht für Nachfolger)."""
    if _gleich_ueber_vorlage(anker, kennung) is False or anker.public != kennung.public:
        return False
    return _aehnlich(anker.name, kennung.name)


def _eingrenzen(anker: TopKennung, treffer: list[TopStand]) -> list[TopStand]:
    """Mehrere Treffer: zuerst gleicher Name, dann gleiche Nummer (jeweils nur, wenn danach noch einer bleibt)."""
    for merkmal in ("name", "number"):
        if len(treffer) <= 1:
            break
        enger = [s for s in treffer if getattr(s.kennung, merkmal) == getattr(anker, merkmal)]
        if enger:
            treffer = enger
    return treffer


def bestaetigte_kennung(ziel: TopStand, stand: Iterable[TopStand], frueher: TopKennung | None = None) -> TopKennung:
    """
    Beschreibung eines Punkts, wie sie ein Anker nach dem Bestätigen trägt: mit den Geschwistern aus der heutigen
    Tagesordnung (``None``, wenn der Punkt selbst nicht darauf steht) und ggf. den Vorlagen der früheren
    Beschreibung, solange die Quelle keine Beratung liefert.
    """
    kennung = ziel.kennung.mit_vorlagen_von(frueher) if frueher is not None else ziel.kennung
    if not ziel.auf_tagesordnung:
        return replace(kennung, geschwister=None)
    geschwister = {
        (str(s.id), s.kennung.name)
        for s in stand
        if s.id != ziel.id and s.auf_tagesordnung and gleicher_top(kennung, s.kennung)
    }
    return replace(kennung, geschwister=tuple(sorted(geschwister)))


def top_zuordnen(anker: TopKennung, objekt: object, stand: Iterable[TopStand]) -> Zuordnung:
    """
    Wo steht der mit ``anker`` beschriebene Punkt heute? ``objekt`` ist die Zeile, an der die Daten hängen,
    ``stand`` die Tagesordnung seiner Sitzung (``tagesordnungen``). Die Kennung im Ergebnis ist die bestätigte
    Beschreibung des Ziels (``bestaetigte_kennung``).
    """
    pk = _uuid(objekt)
    staende = list(stand)
    selbst = next((s for s in staende if s.id == pk), None)
    steht = selbst is not None and selbst.auf_tagesordnung

    if selbst is not None and steht and _derselbe_punkt(anker, selbst.kennung):
        return Zuordnung(BESTAETIGT, selbst.id, bestaetigte_kennung(selbst, staende, anker))

    kandidaten = [s for s in staende if s.id != pk and _kann_nachfolger_sein(anker, s)]
    treffer = _eingrenzen(anker, kandidaten)
    if len(treffer) == 1:
        return Zuordnung(NACHFOLGER, treffer[0].id, bestaetigte_kennung(treffer[0], staende, anker))
    if len(treffer) > 1:
        return Zuordnung(MEHRDEUTIG)
    if selbst is not None and steht and _korrigiert(anker, selbst.kennung):
        return Zuordnung(BESTAETIGT, selbst.id, bestaetigte_kennung(selbst, staende, anker))
    return Zuordnung(ABWEICHEND if steht else ENTFALLEN)


# =============================================================================
# Vorlagen
# =============================================================================


@dataclass(frozen=True)
class VorlagenKennung:
    """Fachliche Beschreibung einer Vorlage: Kommune und Drucksachennummer."""

    body: str
    reference: str = ""
    name: str = ""
    title: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"body": self.body, "reference": self.reference, "name": self.name, "title": self.title}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> VorlagenKennung | None:
        if not data or not data.get("body"):
            return None
        return cls(
            body=str(data["body"]),
            reference=str(data.get("reference") or ""),
            name=str(data.get("name") or ""),
            title=str(data.get("title") or ""),
        )


@dataclass(frozen=True)
class VorlagenStand:
    """Eine Vorlage, wie sie heute im Bestand steht."""

    id: uuid.UUID
    kennung: VorlagenKennung
    geloescht: bool
    geaendert: datetime | None


_VORLAGEN_FELDER = ("id", "body_id", "reference", "name", "deleted", "updated_at")


def _vorlagen_stand(row: Mapping[str, Any]) -> VorlagenStand:
    return VorlagenStand(
        id=row["id"],
        kennung=VorlagenKennung(
            body=str(row["body_id"] or ""),
            reference=(row["reference"] or "").strip(),
            name=name_key(row["name"]),
            title=_titel(row["name"]),
        ),
        geloescht=bool(row["deleted"]),
        geaendert=row["updated_at"],
    )


def vorlagen(paper_ids: Iterable[object]) -> dict[uuid.UUID, VorlagenStand]:
    """Heutiger Stand der Vorlagen (fehlende Kennungen fehlen im Ergebnis)."""
    ids = [pk for pk in (_uuid(v) for v in paper_ids) if pk]
    if not ids:
        return {}
    return {row["id"]: _vorlagen_stand(row) for row in OParlPaper.objects.filter(pk__in=ids).values(*_VORLAGEN_FELDER)}


def vorlagen_mit_nummer(anker: VorlagenKennung) -> list[VorlagenStand]:
    """Nicht gelöschte Vorlagen derselben Kommune mit derselben Drucksachennummer."""
    gesucht = reference_key(anker.reference)
    body = _uuid(anker.body)
    if body is None or not gesucht:
        return []
    # Leerraum an beliebiger Stelle zulassen (wie ``reference_key``), Groß/klein egal
    muster = r"^\s*" + r"\s*".join(re.escape(zeichen) for zeichen in gesucht) + r"\s*$"
    rows = OParlPaper.objects.filter(body_id=body, deleted=False, reference__iregex=muster).values(*_VORLAGEN_FELDER)
    return [s for s in map(_vorlagen_stand, rows) if reference_key(s.kennung.reference) == gesucht]


def vorlage_zuordnen(
    anker: VorlagenKennung, objekt: object, stand: VorlagenStand | None, kandidaten: Iterable[VorlagenStand]
) -> Zuordnung:
    """Wo steht die mit ``anker`` beschriebene Vorlage heute? ``kandidaten`` aus ``vorlagen_mit_nummer``."""
    pk = _uuid(objekt)
    if stand is not None and not stand.geloescht:
        return Zuordnung(BESTAETIGT, stand.id, stand.kennung)
    gesucht = reference_key(anker.reference)
    # Auch ein einzelner Treffer braucht einen ähnlichen Namen: Nummern ohne Jahresteil werden wiederverwendet.
    treffer = [
        k
        for k in kandidaten
        if k.id != pk
        and not k.geloescht
        and gesucht
        and k.kennung.body == anker.body
        and reference_key(k.kennung.reference) == gesucht
        and _aehnlich(anker.name, k.kennung.name)
    ]
    if len(treffer) > 1:
        treffer = [k for k in treffer if k.kennung.name == anker.name] or treffer
    if len(treffer) == 1:
        return Zuordnung(NACHFOLGER, treffer[0].id, treffer[0].kennung)
    if len(treffer) > 1:
        return Zuordnung(MEHRDEUTIG)
    return Zuordnung(ENTFALLEN)


# =============================================================================
# Sitzungen (Issue #868)
# =============================================================================


@dataclass(frozen=True)
class SitzungsKennung:
    """
    Fachliche Beschreibung einer Sitzung: Kommune, Tag und Beginn, Gremien und Name. Die Gremien stehen mit ihrem
    Namen da, nicht mit ihrer Kennung: Sie bleiben, auch wenn eine Quelle die Gremien neu veröffentlicht.
    """

    body: str
    #: Tag des Beginns in Ortszeit (ISO), leer ohne Beginn
    day: str = ""
    #: Beginn in Ortszeit auf die Minute (ISO), leer ohne Beginn
    start: str = ""
    organizations: tuple[str, ...] = ()
    name: str = ""
    title: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "body": self.body,
            "day": self.day,
            "start": self.start,
            "organizations": list(self.organizations),
            "name": self.name,
            "title": self.title,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> SitzungsKennung | None:
        if not data or not data.get("body"):
            return None
        return cls(
            body=str(data["body"]),
            day=str(data.get("day") or ""),
            start=str(data.get("start") or ""),
            organizations=tuple(sorted({str(o) for o in data.get("organizations") or () if o})),
            name=str(data.get("name") or ""),
            title=str(data.get("title") or ""),
        )


@dataclass(frozen=True)
class SitzungsStand:
    """Eine Sitzung, wie sie heute im Bestand steht."""

    id: uuid.UUID
    kennung: SitzungsKennung
    geloescht: bool
    geaendert: datetime | None


_SITZUNGS_FELDER = ("id", "body_id", "start", "name", "deleted", "updated_at")


def _gremien_je_sitzung(meeting_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, tuple[str, ...]]:
    """Namen der Gremien je Sitzung (``name_key``), eine Abfrage."""
    durch = OParlMeeting.organizations.through
    gremien: dict[uuid.UUID, set[str]] = {}
    rows = durch.objects.filter(oparlmeeting_id__in=list(meeting_ids)).values_list(
        "oparlmeeting_id", "oparlorganization__name"
    )
    for meeting_id, name in rows:
        if schluessel := name_key(name):
            gremien.setdefault(meeting_id, set()).add(schluessel)
    return {pk: tuple(sorted(namen)) for pk, namen in gremien.items()}


def _sitzungs_stand(row: Mapping[str, Any], gremien: tuple[str, ...]) -> SitzungsStand:
    beginn = timezone.localtime(row["start"]) if row["start"] is not None else None
    return SitzungsStand(
        id=row["id"],
        kennung=SitzungsKennung(
            body=str(row["body_id"] or ""),
            day=beginn.date().isoformat() if beginn else "",
            start=beginn.replace(second=0, microsecond=0).isoformat() if beginn else "",
            organizations=gremien,
            name=name_key(row["name"]),
            title=_titel(row["name"]),
        ),
        geloescht=bool(row["deleted"]),
        geaendert=row["updated_at"],
    )


def _sitzungs_staende(rows: Iterable[Mapping[str, Any]]) -> list[SitzungsStand]:
    zeilen = list(rows)
    gremien = _gremien_je_sitzung(row["id"] for row in zeilen)
    return [_sitzungs_stand(row, gremien.get(row["id"], ())) for row in zeilen]


def sitzungen(meeting_ids: Iterable[object]) -> dict[uuid.UUID, SitzungsStand]:
    """Heutiger Stand der Sitzungen, auch gelöschter (fehlende Kennungen fehlen im Ergebnis). Zwei Abfragen."""
    ids = [pk for pk in (_uuid(v) for v in meeting_ids) if pk]
    if not ids:
        return {}
    rows = OParlMeeting.objects.filter(pk__in=ids).values(*_SITZUNGS_FELDER)
    return {stand.id: stand for stand in _sitzungs_staende(rows)}


def sitzungen_am_tag(anker: SitzungsKennung) -> list[SitzungsStand]:
    """Nicht gelöschte Sitzungen derselben Kommune am selben Tag (Ortszeit): mögliche Nachfolger."""
    body = _uuid(anker.body)
    if body is None or not anker.day:
        return []
    try:
        tag = timezone.make_aware(datetime.combine(date.fromisoformat(anker.day), time.min))
    except ValueError:
        return []
    rows = OParlMeeting.objects.filter(
        body_id=body, deleted=False, start__gte=tag, start__lt=tag + timedelta(days=1)
    ).values(*_SITZUNGS_FELDER)
    return _sitzungs_staende(rows)


def _gleiche_sitzung(anker: SitzungsKennung, kennung: SitzungsKennung) -> bool:
    """
    Dieselbe Sitzung: Kommune, Tag und Gremien gleich, dazu derselbe Beginn oder ein ähnlicher Name. Ohne Gremien
    auf beiden Seiten muss beides stimmen (an einem Tag tagen oft mehrere Gremien).
    """
    if anker.body != kennung.body or not anker.day or anker.day != kennung.day:
        return False
    if anker.organizations != kennung.organizations:
        return False
    gleicher_beginn = bool(anker.start) and anker.start == kennung.start
    if not anker.organizations:
        return gleicher_beginn and _aehnlich(anker.name, kennung.name)
    return gleicher_beginn or _aehnlich(anker.name, kennung.name)


def sitzung_zuordnen(
    anker: SitzungsKennung, objekt: object, stand: SitzungsStand | None, kandidaten: Iterable[SitzungsStand]
) -> Zuordnung:
    """
    Wo steht die mit ``anker`` beschriebene Sitzung heute? ``kandidaten`` aus ``sitzungen_am_tag``.

    Eine Sitzung, die nicht gelöscht ist, bleibt dieselbe: Neue Adressen ohne Löschmeldung lassen sich bei Sitzungen
    nicht von einer zweiten Sitzung am selben Tag unterscheiden. Ist sie gelöscht, ist Nachfolger nur genau eine
    andere, nicht gelöschte Sitzung, die ``_gleiche_sitzung`` erfüllt; mehrere grenzen Beginn und Name ein.
    """
    pk = _uuid(objekt)
    if stand is not None and not stand.geloescht:
        return Zuordnung(BESTAETIGT, stand.id, stand.kennung)
    treffer = [k for k in kandidaten if k.id != pk and not k.geloescht and _gleiche_sitzung(anker, k.kennung)]
    for merkmal in ("start", "name"):
        if len(treffer) <= 1:
            break
        treffer = [k for k in treffer if getattr(k.kennung, merkmal) == getattr(anker, merkmal)] or treffer
    if len(treffer) == 1:
        return Zuordnung(NACHFOLGER, treffer[0].id, treffer[0].kennung)
    if len(treffer) > 1:
        return Zuordnung(MEHRDEUTIG)
    return Zuordnung(ENTFALLEN)


def nachfolgende_sitzung(meeting_id: object) -> Zuordnung:
    """
    Wo steht eine Sitzung heute, nach ihrem eigenen Stand im Bestand (``sitzung_zuordnen``)? Damit suchen die Punkte
    einer gelöschten Sitzung ihre Nachfolger in der neuen. ``ENTFALLEN``, wenn es die Sitzung nicht gibt.
    """
    pk = _uuid(meeting_id)
    stand = sitzungen([pk]).get(pk) if pk else None
    if stand is None:
        return Zuordnung(ENTFALLEN)
    if not stand.geloescht:
        return Zuordnung(BESTAETIGT, stand.id, stand.kennung)
    return sitzung_zuordnen(stand.kennung, stand.id, stand, sitzungen_am_tag(stand.kennung))


# =============================================================================
# Dateien (Issue #868)
# =============================================================================


@dataclass(frozen=True)
class DateiKennung:
    """
    Fachliche Beschreibung einer Datei: Kommune und Inhalt (SHA-256 der abgerufenen Datei), dazu Name und Größe für
    die Anzeige. Eine neue Fassung ist eine andere Datei; dieselbe ist nur derselbe Inhalt.
    """

    body: str
    sha256: str = ""
    name: str = ""
    title: str = ""
    size: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"body": self.body, "sha256": self.sha256, "name": self.name, "title": self.title, "size": self.size}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> DateiKennung | None:
        if not data or not data.get("body"):
            return None
        groesse = data.get("size")
        return cls(
            body=str(data["body"]),
            sha256=str(data.get("sha256") or ""),
            name=str(data.get("name") or ""),
            title=str(data.get("title") or ""),
            size=groesse if isinstance(groesse, int) else None,
        )


@dataclass(frozen=True)
class DateiStand:
    """Eine Datei, wie sie heute im Bestand steht."""

    id: uuid.UUID
    kennung: DateiKennung
    geloescht: bool
    geaendert: datetime | None


_DATEI_FELDER = (
    "id",
    "body_id",
    "paper__body_id",
    "meeting__body_id",
    "sha256_hash",
    "name",
    "file_name",
    "size",
    "deleted",
    "updated_at",
)


def _datei_stand(row: Mapping[str, Any]) -> DateiStand:
    kommune = row["body_id"] or row["paper__body_id"] or row["meeting__body_id"]
    name = row["name"] or row["file_name"]
    return DateiStand(
        id=row["id"],
        kennung=DateiKennung(
            body=str(kommune or ""),
            sha256=(row["sha256_hash"] or "").strip().lower(),
            name=name_key(name),
            title=_titel(name),
            size=row["size"],
        ),
        geloescht=bool(row["deleted"]),
        geaendert=row["updated_at"],
    )


def dateien(file_ids: Iterable[object]) -> dict[uuid.UUID, DateiStand]:
    """Heutiger Stand der Dateien, auch gelöschter (fehlende Kennungen fehlen im Ergebnis). Eine Abfrage."""
    ids = [pk for pk in (_uuid(v) for v in file_ids) if pk]
    if not ids:
        return {}
    rows = OParlFile.objects.filter(pk__in=ids).values(*_DATEI_FELDER)
    return {row["id"]: _datei_stand(row) for row in rows}


def dateien_mit_inhalt(anker: DateiKennung) -> list[DateiStand]:
    """Nicht gelöschte Dateien mit demselben Inhalt (SHA-256): mögliche Nachfolger; die Kommune prüft die Zuordnung."""
    if not anker.sha256:
        return []
    rows = OParlFile.objects.filter(sha256_hash=anker.sha256, deleted=False).values(*_DATEI_FELDER)
    return [_datei_stand(row) for row in rows]


def datei_zuordnen(
    anker: DateiKennung, objekt: object, stand: DateiStand | None, kandidaten: Iterable[DateiStand]
) -> Zuordnung:
    """
    Wo steht die mit ``anker`` beschriebene Datei heute? ``kandidaten`` aus ``dateien_mit_inhalt``.

    Eine nicht gelöschte Datei bleibt dieselbe. Nachfolger einer gelöschten ist nur genau eine andere, nicht gelöschte
    Datei derselben Kommune mit demselben Inhalt; ohne bekannten Inhalt gibt es keinen. Mehrere grenzt der Name ein.
    """
    pk = _uuid(objekt)
    if stand is not None and not stand.geloescht:
        return Zuordnung(BESTAETIGT, stand.id, stand.kennung)
    treffer = [
        k
        for k in kandidaten
        if k.id != pk
        and not k.geloescht
        and anker.sha256
        and k.kennung.sha256 == anker.sha256
        and k.kennung.body == anker.body
    ]
    if len(treffer) > 1:
        treffer = [k for k in treffer if k.kennung.name == anker.name] or treffer
    if len(treffer) == 1:
        return Zuordnung(NACHFOLGER, treffer[0].id, treffer[0].kennung)
    if len(treffer) > 1:
        return Zuordnung(MEHRDEUTIG)
    return Zuordnung(ENTFALLEN)
