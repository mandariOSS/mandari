# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Neue Abbildung der Suchindizes neben der alten aufbauen und über Aliasse umstellen (Issue #940).

Bedient wird das von ``manage.py suchindex_umbau``; die Funktionen hier geben Daten zurück, die Ausgabe macht der
Befehl. Der Ablauf:

1. ``aufbauen``: legt ``<index>_v3`` an und baut ihn einmal aus dem Bestand (``abonnement.vollbau``), mit externer
   Version gleich der höchsten Folgenummer **vor** dem Lesen. Diese Folgenummer steht danach als ``_meta.stand`` im
   Index. Gelesen wird weiter aus dem alten Index; die Suche merkt nichts.
2. ``nachholen``: Ereignisse nach ``_meta.stand`` noch einmal zustellen, aber nur in die neuen Indizes
   (``abonnement.nachholen``). Beliebig oft, etwa direkt vor dem Vergleich.
3. ``vergleichen``: Zahl der Dokumente je Index und Kommune, dazu eine Zufallsstichprobe gemeinsamer Dokumente mit den
   Feldern, die abweichen (ohne die Felder, die nur die neue Abbildung hat).
4. ``umstellen``: nachholen, dann in **einem** Aufruf von ``_aliases`` den Namen auf den neuen Index legen. Liegt unter
   dem Namen noch ein Index (vor der ersten Umstellung heißt der alte Index ``papers``), wird er zuvor schreibgesperrt
   und nach ``papers_v2`` geklont (Rückweg); im selben Aufruf entfernt ``remove_index`` ihn und ``add`` legt den Alias
   an. Danach noch einmal nachholen: Was das Abonnement um den Wechsel herum schrieb, kommt so in der neuen Abbildung an.
5. ``zurueck``: den Alias wieder auf den Index der vorigen Abbildung legen und nachholen, was er seit dem Wechsel
   verpasst hat (ab ``_meta.abgeloest_bei``, dem Cursor des Abonnements beim Wechsel).

**Warum nachholen und nicht doppelt schreiben:** Das Journal hält jedes Ereignis 90 Tage, und die externe Version
(Folgenummer) macht jede Zustellung wiederholbar. Nachholen braucht deshalb keinen Eingriff in den laufenden Worker:
Ein Fehler im neuen Index (etwa ein abgelehntes Feld) hält das Abonnement für die Live-Suche nicht an, und ein
abgebrochener Aufbau hinterlässt nur einen Index, den niemand liest. Doppelt schreiben hätte jeden Batch an zwei
Indizes gebunden. Die Lücke um den Wechsel schließt das zweite Nachholen: Es liest den Bestand nach dem Wechsel und
schreibt mit ``external_gte``; das Abonnement schreibt mit ``external`` und verliert bei gleicher Version.

Nichts geht verloren, solange die Ereignisse seit ``_meta.stand`` noch im Journal stehen (``JournalLueckeError``); ein
Aufbau, der älter ist als die Aufbewahrung, muss neu gebaut werden.
"""

from __future__ import annotations

import logging
import random
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Final

from django.conf import settings
from django.utils import timezone

from apps.events.dispatch import head_seq
from apps.events.models import Event, Subscription
from insight_search import abonnement
from insight_search.indices import (
    ABBILDUNG_ALT,
    ABBILDUNG_NEU,
    INDEXES,
    NEUE_FELDER,
    Belegung,
    belegung,
    index_configs,
    meta_setzen,
    parse_physical,
    physical_name,
    synonyms,
)
from insight_search.schatten import ZEITSTEMPEL_DER_QUELLE, differing_fields

logger = logging.getLogger(__name__)

#: Kommunen je Zählung (Aggregation über ``body_id``)
_MAX_KOMMUNEN: Final = 1000
#: Große Textfelder: nicht in die Stichprobe laden (ihr Inhalt kommt aus derselben Quelle wie ``text_preview``)
_GROSSE_FELDER: Final = ("text_content", "file_contents_preview")
#: Zuschlag auf die Größe des alten Index für die Schätzung des Speicherbedarfs (Komposita, Facettenfelder)
ZUSCHLAG: Final = 1.3
#: Warten auf den Klon des alten Index
_KLON_WARTEN: Final = "5m"


class UmbauError(Exception):
    """Ein Schritt ist im jetzigen Zustand nicht möglich; die Meldung sagt, was zu tun ist."""


class JournalLueckeError(UmbauError):
    """Ereignisse seit dem Stand des Index stehen nicht mehr im Journal."""


# --- Stand ----------------------------------------------------------------------------------------------------------


@dataclass
class IndexStand:
    index: str
    #: Index hinter dem Namen (``papers`` ohne Alias, ``papers_v3`` mit Alias); leer: fehlt
    live: str | None
    alias: bool
    abbildung_live: int
    live_dokumente: int = 0
    live_bytes: int = 0
    #: weitere Indizes dieses Namens (``papers_v2``, ``papers_v3``) mit Dokumenten, Größe und ``_meta``
    weitere: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Stand:
    schalter_abonnement: str
    abbildung_neuinstallation: int
    cursor: int | None
    hoechste_folgenummer: int
    indizes: list[IndexStand] = field(default_factory=list)
    #: je Knoten: Platte frei/gesamt, Heap belegt/maximal (Bytes)
    knoten: list[dict[str, Any]] = field(default_factory=list)
    #: geschätzter Platzbedarf eines Neuaufbaus (alle alten Indizes × ``ZUSCHLAG``)
    bedarf_bytes: int = 0
    fehler: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _groesse(es: Any, name: str) -> tuple[int, int]:
    stats = es.indices.stats(index=name, metric="store,docs")
    primaer = stats["_all"]["primaries"]
    return int(primaer.get("docs", {}).get("count", 0)), int(primaer["store"]["size_in_bytes"])


def _alle_physischen(es: Any) -> dict[str, dict[str, Any]]:
    """Alle Indizes der Suchnamen mit Version (``papers``, ``papers_v2``, ``papers_v3`` …) und ihrem ``_meta``."""
    muster = ",".join(f"{index},{index}_v*" for index in INDEXES)
    antwort: dict[str, Any] = dict(es.indices.get_mapping(index=muster, ignore_unavailable=True, allow_no_indices=True))
    ergebnis: dict[str, dict[str, Any]] = {}
    for name, eintrag in antwort.items():
        if parse_physical(name) is None:
            continue
        mappings = dict((eintrag or {}).get("mappings") or {})
        ergebnis[name] = dict(mappings.get("_meta") or {})
    return ergebnis


def cursor() -> int | None:
    """Cursor des Abonnements ``suchindex`` (letzte zugestellte Folgenummer); ``None``, wenn es fehlt."""
    return Subscription.objects.filter(name=abonnement.NAME).values_list("cursor_seq", flat=True).first()


def stand(es: Any) -> Stand:
    """Belegung der Namen, weitere Indizes je Name, Größen, Platz und Heap der Knoten; Fehler landen in ``fehler``."""
    ergebnis = Stand(
        schalter_abonnement=settings.SEARCH_INDEX_SUBSCRIPTION,
        abbildung_neuinstallation=int(settings.SEARCH_INDEX_ABBILDUNG),
        cursor=cursor(),
        hoechste_folgenummer=head_seq(),
    )
    try:
        belegt = belegung(es)
        alle = _alle_physischen(es)
        for index in INDEXES:
            eintrag = belegt[index]
            zeile = IndexStand(
                index=index, live=eintrag.physisch, alias=eintrag.alias, abbildung_live=eintrag.abbildung
            )
            if eintrag.physisch is not None:
                zeile.live_dokumente, zeile.live_bytes = _groesse(es, eintrag.physisch)
                ergebnis.bedarf_bytes += int(zeile.live_bytes * ZUSCHLAG)
            for name, meta in sorted(alle.items()):
                teile = parse_physical(name)
                if teile is None or teile[0] != index or name == eintrag.physisch:
                    continue
                dokumente, groesse = _groesse(es, name)
                zeile.weitere.append({"name": name, "dokumente": dokumente, "bytes": groesse, "meta": meta})
            ergebnis.indizes.append(zeile)
        knoten = es.nodes.stats(metric="fs,jvm")["nodes"]
        for kennung, werte in knoten.items():
            platte = (werte.get("fs") or {}).get("total") or {}
            heap = (werte.get("jvm") or {}).get("mem") or {}
            ergebnis.knoten.append(
                {
                    "knoten": str(werte.get("name") or kennung),
                    "platte_frei_bytes": int(platte.get("available_in_bytes", 0)),
                    "platte_gesamt_bytes": int(platte.get("total_in_bytes", 0)),
                    "heap_belegt_bytes": int(heap.get("heap_used_in_bytes", 0)),
                    "heap_max_bytes": int(heap.get("heap_max_in_bytes", 0)),
                }
            )
    except Exception as exc:  # noqa: BLE001 – der Stand der Datenbank soll trotzdem erscheinen
        ergebnis.fehler = f"{type(exc).__name__}: {exc}"
    return ergebnis


# --- Aufbauen -------------------------------------------------------------------------------------------------------


def _auswahl(indizes: Iterable[str] | None) -> list[str]:
    gewaehlt = list(indizes or INDEXES)
    for index in gewaehlt:
        if index not in INDEXES:
            raise UmbauError(f"Unbekannter Suchindex: {index}")
    return gewaehlt


def _neu_anlegen(es: Any, index: str, version: int, *, ersetzen: bool) -> str:
    name = physical_name(index, version)
    if es.indices.exists(index=name):
        if not ersetzen:
            raise UmbauError(f"{name} existiert schon (mit --neu wird er gelöscht und neu gebaut)")
        es.indices.delete(index=name)
    config = index_configs(synonyms(), version)[index]
    einstellungen = {**config["settings"], "refresh_interval": "-1"}
    mappings = {**config["mappings"], "_meta": {"abbildung": version, "aufbau": "laeuft"}}
    es.indices.create(index=name, settings=einstellungen, mappings=mappings)
    return name


def aufbauen(
    es: Any,
    *,
    version: int = ABBILDUNG_NEU,
    indizes: Iterable[str] | None = None,
    kommunen: list[uuid.UUID] | None = None,
    ersetzen: bool = False,
) -> dict[str, dict[str, Any]]:
    """
    Baut ``<index>_v<version>`` aus dem Bestand (alle oder die gewählten Indizes; ``kommunen`` nur zur Probe, ein
    Teilaufbau lässt sich nicht umstellen). Gibt je Index Name, Stand und Zählung zurück.
    """
    gewaehlt = _auswahl(indizes)
    belegt = belegung(es, tuple(gewaehlt))
    for index in gewaehlt:
        if belegt[index].physisch == physical_name(index, version):
            raise UmbauError(f"{physical_name(index, version)} ist schon live; erst zurück, dann neu bauen")
    ergebnis: dict[str, dict[str, Any]] = {}
    for index in gewaehlt:
        # Vor dem Lesen: Alles danach holt ``nachholen`` nach
        folgenummer = head_seq()
        name = _neu_anlegen(es, index, version, ersetzen=ersetzen)
        logger.info("Suchindex-Umbau: %s wird aufgebaut (Stand %s)", name, folgenummer)
        tally = abonnement.vollbau(
            es, index, list(kommunen or []), folgenummer, shadow=False, ziel=name, abbildung=version
        )
        es.indices.put_settings(index=name, settings={"index": {"refresh_interval": None}})
        es.indices.refresh(index=name)
        vollstaendig = not tally.unavailable
        meta_setzen(
            es,
            name,
            aufbau="fertig" if vollstaendig else "unvollstaendig",
            stand=folgenummer,
            aufgebaut=timezone.now().isoformat(timespec="seconds"),
            kommunen=sorted(str(kommune) for kommune in kommunen) if kommunen else None,
        )
        ergebnis[index] = {"name": name, "stand": folgenummer, "vollstaendig": vollstaendig, **tally.as_dict()}
    return ergebnis


# --- Nachholen ------------------------------------------------------------------------------------------------------


def _meta(es: Any, name: str) -> dict[str, Any]:
    antwort: dict[str, Any] = dict(es.indices.get_mapping(index=name))
    eintrag: Mapping[str, Any] = next(iter(antwort.values()), {})
    mappings = dict(eintrag.get("mappings") or {})
    return dict(mappings.get("_meta") or {})


def journal_reicht(von: int) -> bool:
    """
    Stehen alle Ereignisse nach ``von`` noch im Journal? Die Aufbewahrung löscht die ältesten zuerst: Steht noch ein
    Ereignis bis ``von`` darin, fehlt keines danach. Ein leeres Journal oder ``von`` 0 reicht immer.
    """
    if von <= 0 or not Event.objects.exists():
        return True
    return Event.objects.filter(seq__isnull=False, seq__lte=von).exists()


def _nachholen_in(
    es: Any,
    ziele: Mapping[str, tuple[str, int, int]],
    *,
    bis: int | None = None,
    alive: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """
    Ereignisse nach dem kleinsten Stand der ``ziele`` (Index → (Name, Abbildung, Stand)) bis ``bis`` (Standard: die
    höchste Folgenummer jetzt) in diese Indizes nachholen; danach steht ``bis`` als ``_meta.stand`` darin.
    """
    if not ziele:
        return {"von": None, "bis": None}
    von = min(eintrag[2] for eintrag in ziele.values())
    if not journal_reicht(von):
        raise JournalLueckeError(
            f"Ereignisse seit Folgenummer {von} stehen nicht mehr im Journal; die Indizes neu aufbauen"
        )
    bis = head_seq() if bis is None else bis
    tally = abonnement.Tally()
    if bis > von:
        tally = abonnement.nachholen(
            es,
            von=von,
            bis=bis,
            namen={index: eintrag[0] for index, eintrag in ziele.items()},
            abbildung={index: eintrag[1] for index, eintrag in ziele.items()},
            alive=alive,
        )
    if tally.unavailable:
        raise UmbauError(f"Elasticsearch nicht verfügbar, {tally.unavailable} Dokumente nicht geschrieben; wiederholen")
    for name, _, _ in ziele.values():
        meta_setzen(es, name, stand=bis)
        es.indices.refresh(index=name)
    return {"von": von, "bis": bis, **tally.as_dict()}


def _aufgebaute(es: Any, version: int, indizes: Iterable[str], *, ganz: bool) -> dict[str, tuple[str, int, int]]:
    """Die aufgebauten Indizes der Abbildung (Index → (Name, Abbildung, Stand)); ``ganz``: auch kein Teilaufbau."""
    ziele: dict[str, tuple[str, int, int]] = {}
    for index in indizes:
        name = physical_name(index, version)
        if not es.indices.exists(index=name):
            raise UmbauError(f"{name} fehlt (manage.py suchindex_umbau aufbauen)")
        meta = _meta(es, name)
        if meta.get("aufbau") != "fertig" or not isinstance(meta.get("stand"), int):
            raise UmbauError(f"{name} ist nicht fertig aufgebaut (aufbau={meta.get('aufbau')}); neu aufbauen")
        if ganz and meta.get("kommunen"):
            raise UmbauError(f"{name} enthält nur einen Teil der Kommunen; ohne --kommune neu aufbauen")
        # War der Index schon einmal live (umgestellt und zurück), steht in ihm alles bis zum Rückweg
        abgeloest = meta.get("abgeloest_bei")
        stand = abgeloest if isinstance(abgeloest, int) and abgeloest > meta["stand"] else meta["stand"]
        ziele[index] = (name, version, int(stand))
    return ziele


def nachholen(
    es: Any,
    *,
    version: int = ABBILDUNG_NEU,
    indizes: Iterable[str] | None = None,
    alive: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Ereignisse seit dem Aufbau in die (noch nicht live gestellten) Indizes der Abbildung ``version`` nachholen."""
    gewaehlt = _auswahl(indizes)
    belegt = belegung(es, tuple(gewaehlt))
    offen = [index for index in gewaehlt if belegt[index].physisch != physical_name(index, version)]
    return _nachholen_in(es, _aufgebaute(es, version, offen, ganz=False), alive=alive)


# --- Vergleichen ----------------------------------------------------------------------------------------------------


@dataclass
class IndexVergleich:
    index: str
    alt: str
    neu: str
    alt_dokumente: int = 0
    neu_dokumente: int = 0
    #: Kommunen mit abweichender Zahl: (Kommune, alt, neu)
    kommunen_abweichend: list[tuple[str, int, int]] = field(default_factory=list)
    stichprobe: int = 0
    fehlt: int = 0
    #: im neuen Index älter als im alten (Version kleiner): nachholen
    aelter: int = 0
    abweichend: int = 0
    felder: dict[str, int] = field(default_factory=dict)
    beispiele_fehlt: list[str] = field(default_factory=list)
    beispiele_abweichend: list[str] = field(default_factory=list)

    @property
    def gleich(self) -> bool:
        return (
            self.alt_dokumente == self.neu_dokumente
            and not self.kommunen_abweichend
            and not self.fehlt
            and not self.abweichend
        )


def _je_kommune(es: Any, name: str) -> dict[str, int]:
    antwort = es.search(index=name, size=0, aggs={"kommunen": {"terms": {"field": "body_id", "size": _MAX_KOMMUNEN}}})
    return {
        str(eintrag["key"]): int(eintrag["doc_count"]) for eintrag in antwort["aggregations"]["kommunen"]["buckets"]
    }


def _zufaellig(es: Any, name: str, anzahl: int, seed: int) -> list[dict[str, Any]]:
    antwort = es.search(
        index=name,
        size=anzahl,
        version=True,
        source_excludes=list(_GROSSE_FELDER),
        query={"function_score": {"query": {"match_all": {}}, "random_score": {"seed": seed, "field": "_seq_no"}}},
    )
    return list(antwort["hits"]["hits"])


def _vergleichsfelder(dokument: Mapping[str, Any], index: str) -> dict[str, Any]:
    weg = NEUE_FELDER[index] | ZEITSTEMPEL_DER_QUELLE
    return {feld: wert for feld, wert in dokument.items() if feld not in weg}


def _gegenstueck(es: Any, index: str, eintrag: Belegung, version: int) -> tuple[str, str]:
    """(alt, neu) für den Vergleich: der Index hinter dem Namen und der der Abbildung ``version`` bzw. der vorige."""
    neu = physical_name(index, version)
    if eintrag.physisch is None:
        raise UmbauError(f"Unter dem Namen {index} liegt kein Index")
    if eintrag.physisch != neu:
        return eintrag.physisch, neu
    # Schon umgestellt: gegen den Index der alten Abbildung
    return neu, physical_name(index, ABBILDUNG_ALT)


def vergleichen(
    es: Any,
    *,
    version: int = ABBILDUNG_NEU,
    indizes: Iterable[str] | None = None,
    stichprobe: int = 200,
    seed: int | None = None,
    beispiele: int = 5,
) -> list[IndexVergleich]:
    """
    Je Index: Dokumente im alten und neuen Index, Kommunen mit abweichender Zahl und eine Zufallsstichprobe aus dem
    alten Index, im neuen gesucht. Verglichen werden die Felder, die beide Abbildungen kennen, ohne die Zeitstempel der
    Quelle; große Textfelder bleiben außen vor.
    """
    gewaehlt = _auswahl(indizes)
    belegt = belegung(es, tuple(gewaehlt))
    rng = random.Random(seed)  # noqa: S311 – Stichprobe, kein Geheimnis
    ergebnis: list[IndexVergleich] = []
    for index in gewaehlt:
        alt, neu = _gegenstueck(es, index, belegt[index], version)
        if not es.indices.exists(index=neu):
            raise UmbauError(f"{neu} fehlt")
        es.indices.refresh(index=neu)
        vergleich = IndexVergleich(index=index, alt=alt, neu=neu)
        vergleich.alt_dokumente = int(es.count(index=alt)["count"])
        vergleich.neu_dokumente = int(es.count(index=neu)["count"])
        zahlen_alt, zahlen_neu = _je_kommune(es, alt), _je_kommune(es, neu)
        vergleich.kommunen_abweichend = sorted(
            (kommune, zahlen_alt.get(kommune, 0), zahlen_neu.get(kommune, 0))
            for kommune in zahlen_alt.keys() | zahlen_neu.keys()
            if zahlen_alt.get(kommune, 0) != zahlen_neu.get(kommune, 0)
        )
        auswahl = _zufaellig(es, alt, stichprobe, rng.randrange(2**31)) if stichprobe else []
        vergleich.stichprobe = len(auswahl)
        gefunden: dict[str, dict[str, Any]] = {}
        if auswahl:
            antwort = es.mget(
                index=neu, ids=[treffer["_id"] for treffer in auswahl], source_excludes=list(_GROSSE_FELDER)
            )
            gefunden = {doc["_id"]: doc for doc in antwort["docs"] if doc.get("found")}
        felder: Counter[str] = Counter()
        fehlt: list[str] = []
        abweichend: list[str] = []
        for treffer in auswahl:
            kennung = treffer["_id"]
            gegen = gefunden.get(kennung)
            if gegen is None:
                fehlt.append(kennung)
                continue
            if int(gegen.get("_version") or 0) < int(treffer.get("_version") or 0):
                vergleich.aelter += 1
                continue
            unterschiede = differing_fields(
                _vergleichsfelder(treffer.get("_source") or {}, index),
                _vergleichsfelder(gegen.get("_source") or {}, index),
            )
            if unterschiede:
                abweichend.append(kennung)
                felder.update(unterschiede)
        vergleich.fehlt = len(fehlt)
        vergleich.abweichend = len(abweichend)
        vergleich.felder = dict(sorted(felder.items()))
        vergleich.beispiele_fehlt = sorted(fehlt)[:beispiele]
        vergleich.beispiele_abweichend = sorted(abweichend)[:beispiele]
        ergebnis.append(vergleich)
    return ergebnis


# --- Umstellen und zurück -------------------------------------------------------------------------------------------


@dataclass
class Wechsel:
    """Ergebnis einer Umstellung oder eines Rückwegs."""

    version: int
    #: Index → (vorher, nachher)
    indizes: dict[str, tuple[str | None, str]] = field(default_factory=dict)
    #: Klone der alten Indizes ohne Alias (``papers`` → ``papers_v2``)
    klone: dict[str, str] = field(default_factory=dict)
    cursor: int | None = None
    nachholen_vorher: dict[str, Any] = field(default_factory=dict)
    nachholen_nachher: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _schreibsperre(es: Any, name: str, *, an: bool) -> None:
    es.indices.put_settings(index=name, settings={"index": {"blocks": {"write": True if an else None}}})


def _klonen(es: Any, index: str, quelle: str, version: int) -> str:
    """Klont den Index ohne Alias (schreibgesperrt) nach ``<index>_v<version>`` (gleiche Abbildung, harte Links)."""
    ziel = physical_name(index, version)
    if es.indices.exists(index=ziel):
        raise UmbauError(f"{ziel} existiert schon; für den Rückweg wird {quelle} dorthin geklont. Erst prüfen/löschen")
    es.indices.clone(index=quelle, target=ziel, wait_for_active_shards="1", timeout=_KLON_WARTEN)
    es.cluster.health(index=ziel, wait_for_status="yellow", timeout=_KLON_WARTEN)
    return ziel


def _aktionen(index: str, vorher: Belegung, nachher: str) -> list[dict[str, Any]]:
    if vorher.physisch is None:
        return [{"add": {"index": nachher, "alias": index}}]
    if vorher.alias:
        return [
            {"remove": {"index": vorher.physisch, "alias": index}},
            {"add": {"index": nachher, "alias": index}},
        ]
    # Der alte Index heißt wie der Alias: im selben Aufruf entfernen (der Klon bleibt für den Rückweg)
    return [{"remove_index": {"index": vorher.physisch}}, {"add": {"index": nachher, "alias": index}}]


def _aufraeumen(es: Any, gesperrt: list[str], klone: Mapping[str, str]) -> None:
    """
    Nach einem gescheiterten Wechsel: Liegt der alte Index noch unter dem Namen (``_aliases`` gilt ganz oder gar
    nicht), den Klon löschen (sonst scheitert die Wiederholung an ihm) und die Sperre lösen. Ist der Wechsel doch
    geschehen (Antwort verloren), bleibt der Klon als Rückweg stehen.
    """
    try:
        jetzt = belegung(es, tuple(gesperrt)) if gesperrt else {}
        for index in gesperrt:
            if jetzt[index].physisch != index:
                continue
            klon = klone.get(index)
            if klon is not None and es.indices.exists(index=klon):
                es.indices.delete(index=klon)
            _schreibsperre(es, index, an=False)
    except Exception:
        logger.exception("Suchindex-Umbau: Aufräumen nach gescheitertem Wechsel unvollständig; Sperren/Klone prüfen")


def _vorbereiten_ohne_abonnement(ohne_abonnement: bool) -> None:
    if settings.SEARCH_INDEX_SUBSCRIPTION != "aktiv" and not ohne_abonnement:
        raise UmbauError(
            "Das Abonnement suchindex schreibt nicht in die Live-Indizes (SEARCH_INDEX_SUBSCRIPTION ist nicht aktiv). "
            "Ohne es hält niemand den neuen Index aktuell; nur mit --ohne-abonnement umstellen"
        )


def umstellen(
    es: Any,
    *,
    version: int = ABBILDUNG_NEU,
    indizes: Iterable[str] | None = None,
    ohne_abonnement: bool = False,
    alive: Callable[[], None] | None = None,
) -> Wechsel:
    """
    Stellt die Namen auf die Indizes der Abbildung ``version`` um (ein Aufruf von ``_aliases`` für alle Indizes).

    Vorher wird nachgeholt; liegt unter einem Namen noch ein Index ohne Alias, wird er schreibgesperrt und nach
    ``<index>_v2`` geklont. Während der Sperre wartet das Abonnement (``TargetUnavailableError``), die Suche liest
    weiter. Nach dem Wechsel holt ein zweites Nachholen nach, was das Abonnement um den Wechsel herum schrieb.
    """
    _vorbereiten_ohne_abonnement(ohne_abonnement)
    gewaehlt = _auswahl(indizes)
    belegt = belegung(es, tuple(gewaehlt))
    offen = [index for index in gewaehlt if belegt[index].physisch != physical_name(index, version)]
    if not offen:
        raise UmbauError(f"Alle gewählten Indizes stehen schon auf der Abbildung {version}")
    ziele = _aufgebaute(es, version, offen, ganz=True)
    wechsel = Wechsel(version=version)
    wechsel.nachholen_vorher = _nachholen_in(es, ziele, alive=alive)

    ohne_alias = [index for index in offen if belegt[index].physisch is not None and not belegt[index].alias]
    for index in ohne_alias:
        if belegt[index].abbildung == version:
            raise UmbauError(f"{index} hat schon die Abbildung {version}, aber keinen Alias; von Hand prüfen")
    gesperrt: list[str] = []
    try:
        for index in ohne_alias:
            _schreibsperre(es, index, an=True)
            gesperrt.append(index)
        # Nach der Sperre steht alles bis zum Cursor im alten Index; danach schreibt niemand mehr hinein
        wechsel.cursor = cursor()
        for index in ohne_alias:
            wechsel.klone[index] = _klonen(es, index, index, belegt[index].abbildung)
        aktionen: list[dict[str, Any]] = []
        for index in offen:
            aktionen.extend(_aktionen(index, belegt[index], ziele[index][0]))
        es.indices.update_aliases(actions=aktionen)
    except Exception:
        _aufraeumen(es, gesperrt, wechsel.klone)
        raise
    for index in offen:
        vorher = belegt[index].physisch
        verlassen = wechsel.klone.get(index, vorher)
        if index in wechsel.klone:
            _schreibsperre(es, wechsel.klone[index], an=False)
        if verlassen is not None:
            meta_setzen(
                es,
                verlassen,
                abbildung=belegt[index].abbildung,
                abgeloest_bei=wechsel.cursor,
                aufbau="fertig",
            )
        meta_setzen(es, ziele[index][0], abgeloest_bei=None)
        wechsel.indizes[index] = (vorher, ziele[index][0])
    logger.warning("Suchindex-Umbau: Namen auf Abbildung %s umgestellt (%s)", version, ", ".join(offen))
    # Was das Abonnement nach dem ersten Nachholen nur in den alten Index schrieb (bis zum Cursor) und was es um den
    # Wechsel herum noch in alter Abbildung schrieb (danach), kommt jetzt in der neuen an
    von = int(wechsel.nachholen_vorher.get("bis") or 0)
    if wechsel.cursor is not None:
        von = min(von, wechsel.cursor)
    wechsel.nachholen_nachher = _nachholen_in(
        es, {index: (name, abb, von) for index, (name, abb, _) in ziele.items()}, alive=alive
    )
    return wechsel


def zurueck(
    es: Any,
    *,
    auf: int = ABBILDUNG_ALT,
    indizes: Iterable[str] | None = None,
    alive: Callable[[], None] | None = None,
) -> Wechsel:
    """
    Legt die Namen wieder auf die Indizes der Abbildung ``auf`` (Standard 2) und holt nach, was sie seit dem Wechsel
    verpasst haben (ab ``_meta.abgeloest_bei``).
    """
    gewaehlt = _auswahl(indizes)
    belegt = belegung(es, tuple(gewaehlt))
    offen = [index for index in gewaehlt if belegt[index].physisch != physical_name(index, auf)]
    if not offen:
        raise UmbauError(f"Alle gewählten Indizes stehen schon auf der Abbildung {auf}")
    ziele: dict[str, tuple[str, int, int]] = {}
    for index in offen:
        if not belegt[index].alias:
            raise UmbauError(f"{index} hat keinen Alias; es gibt keinen Rückweg")
        name = physical_name(index, auf)
        if not es.indices.exists(index=name):
            raise UmbauError(f"{name} fehlt; Rückweg nicht möglich")
        meta = _meta(es, name)
        abgeloest = meta.get("abgeloest_bei", meta.get("stand"))
        if not isinstance(abgeloest, int):
            raise UmbauError(f"{name} nennt keinen Stand (_meta.abgeloest_bei); neu aufbauen statt zurückstellen")
        ziele[index] = (name, auf, abgeloest)
    if not journal_reicht(min(ziel[2] for ziel in ziele.values())):
        raise JournalLueckeError("Ereignisse seit dem Wechsel stehen nicht mehr im Journal; neu aufbauen")
    wechsel = Wechsel(version=auf, cursor=cursor())
    aktionen: list[dict[str, Any]] = []
    for index in offen:
        aktionen.extend(_aktionen(index, belegt[index], ziele[index][0]))
    es.indices.update_aliases(actions=aktionen)
    for index in offen:
        vorher = belegt[index].physisch
        if vorher is not None:
            meta_setzen(es, vorher, abgeloest_bei=wechsel.cursor)
        meta_setzen(es, ziele[index][0], abgeloest_bei=None)
        wechsel.indizes[index] = (vorher, ziele[index][0])
    logger.warning("Suchindex-Umbau: Namen zurück auf Abbildung %s (%s)", auf, ", ".join(offen))
    wechsel.nachholen_nachher = _nachholen_in(es, ziele, alive=alive)
    return wechsel


def loeschen(es: Any, *, version: int, indizes: Iterable[str] | None = None) -> list[str]:
    """Löscht die Indizes ``<index>_v<version>``, die nicht live sind; gibt die gelöschten zurück."""
    gewaehlt = _auswahl(indizes)
    belegt = belegung(es, tuple(gewaehlt))
    geloescht: list[str] = []
    for index in gewaehlt:
        name = physical_name(index, version)
        if belegt[index].physisch == name:
            raise UmbauError(f"{name} ist live und wird nicht gelöscht")
        if es.indices.exists(index=name):
            es.indices.delete(index=name)
            geloescht.append(name)
    return geloescht
