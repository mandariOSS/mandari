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

Nichts geht verloren, solange die Ereignisse seit ``_meta.stand`` noch im Journal stehen (``JournalLueckeError``,
geprüft an der festgehaltenen Grenze des Aufräumens, vor und nach dem Nachholen); ein Aufbau, der älter ist als die
Aufbewahrung, muss neu gebaut werden. Lehnt Elasticsearch Dokumente ab, gilt ein Aufbau als unvollständig und ein
Nachholen als gescheitert; ``_meta.stand`` bleibt dann stehen, die Wiederholung stellt dieselben Ereignisse noch einmal zu.

**Wiederholbar:** Alles, was zum Wechsel gehört (Klon, dessen ``_meta``, ``_meta.nachlauf_ab`` im Ziel), steht vor dem
Aufruf von ``_aliases`` fest. Scheitert ein Schritt davor, räumt ``_aufraeumen`` Sperre und Klon dieses Versuchs weg.
Scheitert der Nachlauf danach, bleibt ``nachlauf_ab`` im live gestellten Index stehen: Ein erneutes ``umstellen``,
``zurueck`` oder ``nachholen`` schließt ihn ab. Die Schritte, die Indizes anlegen, löschen oder Namen umlegen, prüfen
die Belegung unter einer gemeinsamen Sperre (``_sperre``).
"""

from __future__ import annotations

import contextlib
import logging
import random
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Final

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from apps.events import pruning
from apps.events.dispatch import head_seq
from apps.events.models import Subscription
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
#: ``_meta`` des live gestellten Index: Der Nachlauf nach dem Wechsel steht ab dieser Folgenummer noch aus
NACHLAUF: Final = "nachlauf_ab"
#: Schlüssel der Sperre der Umbauschritte (``pg_try_advisory_xact_lock``, "umbau" in ASCII)
SPERRE: Final = 0x756D626175


class UmbauError(Exception):
    """Ein Schritt ist im jetzigen Zustand nicht möglich; die Meldung sagt, was zu tun ist."""


class JournalLueckeError(UmbauError):
    """Ereignisse seit dem Stand des Index stehen nicht mehr im Journal."""


def _sperre_frei() -> bool:
    """Nimmt die Sperre der Umbauschritte bis zum Ende der Transaktion, ohne zu warten; ``False``: Sie ist belegt."""
    if connection.vendor != "postgresql":
        return True  # SQLite (Tests) läuft nicht nebenläufig
    with connection.cursor() as abfrage:
        abfrage.execute("SELECT pg_try_advisory_xact_lock(%s)", [SPERRE])
        zeile = abfrage.fetchone()
    return bool(zeile and zeile[0])


#: So lange wartet der Abschluss eines Aufbaus auf die Sperre (die übrigen Schritte halten sie nur kurz)
SPERRE_WARTEN_SEKUNDEN: Final = 120.0


@contextlib.contextmanager
def _sperre(*, warten: float = 0.0) -> Iterator[None]:
    """
    Schritte, die Indizes anlegen, löschen oder Namen umlegen, nacheinander: von der Prüfung der Belegung bis zur
    Änderung. Sonst könnte ``loeschen`` einen Index als inaktiv lesen, ``zurueck`` den Namen darauf legen und
    ``loeschen`` danach den Index löschen, aus dem die Suche liest. Läuft schon ein Schritt, scheitert der zweite sofort;
    ``warten``: höchstens so viele Sekunden auf die Sperre warten (Abschluss eines langen Aufbaus).
    """
    with transaction.atomic():
        frist = time.monotonic() + warten
        while not _sperre_frei():
            if time.monotonic() >= frist:
                raise UmbauError(
                    "Ein anderer Umbauschritt (aufbauen, umstellen, zurueck, loeschen) ändert gerade die Indizes; "
                    "danach wiederholen"
                )
            time.sleep(1.0)
        yield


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
    #: Nachlauf nach einem Wechsel steht ab dieser Folgenummer aus (``umstellen`` bzw. ``zurueck`` wiederholen)
    nachlauf_ab: int | None = None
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
                zeile.nachlauf_ab = _nachlauf_ab(eintrag)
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


def _laufender_aufbau(es: Any, name: str, *, abgebrochen: bool) -> None:
    """
    Ein Index, der gerade aufgebaut wird (``_meta.aufbau = laeuft``), wird weder ersetzt noch gelöscht: Der Aufbau
    schreibt sonst weiter in den Nachfolger, der unter demselben Namen entsteht. ``abgebrochen``: Der Betreiber weiß,
    dass kein Aufbau mehr läuft (abgebrochener Lauf, der Index bleibt auf „laeuft“ stehen).
    """
    if not abgebrochen and _meta(es, name).get("aufbau") == "laeuft":
        raise UmbauError(
            f"{name} wird gerade aufgebaut (aufbau=laeuft). Läuft kein Aufbau mehr, weil er abgebrochen ist: "
            "mit --abgebrochen wiederholen"
        )


def _neu_anlegen(es: Any, index: str, version: int, *, ersetzen: bool, abgebrochen: bool = False) -> tuple[str, str]:
    """Legt ``<index>_v<version>`` an; gibt den Namen und die Kennung dieses Aufbaus (``_meta.aufbau_id``) zurück."""
    name = physical_name(index, version)
    if es.indices.exists(index=name):
        if not ersetzen:
            raise UmbauError(f"{name} existiert schon (mit --neu wird er gelöscht und neu gebaut)")
        _laufender_aufbau(es, name, abgebrochen=abgebrochen)
        es.indices.delete(index=name)
    config = index_configs(synonyms(), version)[index]
    einstellungen = {**config["settings"], "refresh_interval": "-1"}
    kennung = uuid.uuid4().hex
    mappings = {**config["mappings"], "_meta": {"abbildung": version, "aufbau": "laeuft", "aufbau_id": kennung}}
    es.indices.create(index=name, settings=einstellungen, mappings=mappings)
    return name, kennung


def _noch_derselbe(es: Any, name: str, kennung: str) -> bool:
    """
    Steht unter ``name`` noch der Index dieses Aufbaus? Wird er währenddessen gelöscht, legt Elasticsearch ihn beim
    nächsten Schreiben selbst wieder an, mit erratenen Feldtypen und ohne ``_meta``.
    """
    return bool(es.indices.exists(index=name)) and _meta(es, name).get("aufbau_id") == kennung


def aufbauen(
    es: Any,
    *,
    version: int = ABBILDUNG_NEU,
    indizes: Iterable[str] | None = None,
    kommunen: list[uuid.UUID] | None = None,
    ersetzen: bool = False,
    abgebrochen: bool = False,
) -> dict[str, dict[str, Any]]:
    """
    Baut ``<index>_v<version>`` aus dem Bestand (alle oder die gewählten Indizes; ``kommunen`` nur zur Probe, ein
    Teilaufbau lässt sich nicht umstellen). Gibt je Index Name, Stand und Zählung zurück. ``ersetzen`` löscht einen
    vorhandenen Index der Abbildung, einen gerade laufenden Aufbau nur mit ``abgebrochen``.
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
        with _sperre():
            # Unter der Sperre noch einmal: Hat ``umstellen`` oder ``zurueck`` den Namen inzwischen hierher gelegt?
            if belegung(es, (index,))[index].physisch == physical_name(index, version):
                raise UmbauError(f"{physical_name(index, version)} ist schon live; erst zurück, dann neu bauen")
            name, kennung = _neu_anlegen(es, index, version, ersetzen=ersetzen, abgebrochen=abgebrochen)
        logger.info("Suchindex-Umbau: %s wird aufgebaut (Stand %s)", name, folgenummer)
        tally = abonnement.vollbau(
            es, index, list(kommunen or []), folgenummer, shadow=False, ziel=name, abbildung=version
        )
        # Prüfung und Abschluss unter einer Sperre: Sonst könnte ein zweiter Aufbau mit --neu den Index dazwischen
        # ersetzen, und dieser Lauf erklärte dessen noch leeren Index für fertig
        with _sperre(warten=SPERRE_WARTEN_SEKUNDEN):
            if not _noch_derselbe(es, name, kennung):
                raise UmbauError(
                    f"{name} wurde während des Aufbaus gelöscht oder ersetzt; mit --neu noch einmal aufbauen"
                )
            es.indices.put_settings(index=name, settings={"index": {"refresh_interval": None}})
            es.indices.refresh(index=name)
            # Abgelehnte Dokumente fehlen im Index; kommt zu ihnen kein Ereignis mehr, ergänzt sie auch kein Nachholen
            vollstaendig = not tally.unavailable and not tally.rejected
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
    Stehen alle Ereignisse nach ``von`` noch im Journal? Maßgeblich ist die festgehaltene Grenze des Aufräumens
    (``apps.events.pruning``): Aus den verbliebenen Zeilen lässt es sich nicht ablesen, denn die Aufbewahrung lässt die
    Zeilen geparkter Ereignisse einzeln stehen, auch unterhalb gelöschter.
    """
    return pruning.pruned_through(von + 1) is None


def _nachholen_in(
    es: Any,
    ziele: Mapping[str, tuple[str, int, int]],
    *,
    bis: int | None = None,
    alive: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """
    Ereignisse nach dem kleinsten Stand der ``ziele`` (Index → (Name, Abbildung, Stand)) bis ``bis`` (Standard: die
    höchste Folgenummer jetzt) in diese Indizes nachholen; danach steht ``bis`` als ``_meta.stand`` darin, und ein
    ausstehender Nachlauf (``_meta.nachlauf_ab``) ist erledigt. Scheitert ein Dokument, bleibt beides stehen.
    """
    if not ziele:
        return {"von": None, "bis": None}
    von = min(eintrag[2] for eintrag in ziele.values())
    luecke = f"Ereignisse seit Folgenummer {von} stehen nicht mehr im Journal; die Indizes neu aufbauen"
    if not journal_reicht(von):
        raise JournalLueckeError(luecke)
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
    if tally.rejected:
        raise UmbauError(
            f"Elasticsearch hat {tally.rejected} Dokumente abgelehnt (Log: „Suchindex: Dokument abgelehnt“); "
            f"der Stand bleibt bei {von}. Ursache beheben, dann wiederholen"
        )
    # Hat das Aufräumen des Journals während des Lesens Ereignisse gelöscht, fehlen sie womöglich
    if not journal_reicht(von):
        raise JournalLueckeError(luecke)
    for name, _, _ in ziele.values():
        meta_setzen(es, name, stand=bis, **{NACHLAUF: None})
        es.indices.refresh(index=name)
    return {"von": von, "bis": bis, **tally.as_dict()}


def _nachlauf_ab(eintrag: Belegung) -> int | None:
    """Folgenummer, ab der der Nachlauf eines Wechsels für den live gestellten Index noch aussteht."""
    wert = eintrag.meta.get(NACHLAUF)
    return wert if eintrag.alias and isinstance(wert, int) and not isinstance(wert, bool) else None


def _mit_nachlauf(stand: int, meta: Mapping[str, Any]) -> int:
    """Stand eines Index, der nicht live ist: Stand ein Nachlauf noch aus, als er abgelöst wurde, fehlt alles ab dort."""
    ab = meta.get(NACHLAUF)
    return min(stand, ab) if isinstance(ab, int) and not isinstance(ab, bool) else stand


def _ausstehende(belegt: Mapping[str, Belegung], indizes: Iterable[str]) -> dict[str, tuple[str, int, int]]:
    """Live gestellte Indizes, deren Nachlauf nach dem Wechsel aussteht (Index → (Name, Abbildung, Stand))."""
    ziele: dict[str, tuple[str, int, int]] = {}
    for index in indizes:
        eintrag = belegt[index]
        ab = _nachlauf_ab(eintrag)
        if ab is not None and eintrag.physisch is not None:
            ziele[index] = (eintrag.physisch, eintrag.abbildung, ab)
    return ziele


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
        # War der Index schon einmal live (umgestellt und zurück), steht in ihm alles bis zum Rückweg, außer ein
        # Nachlauf nach seinem Wechsel steht noch aus
        abgeloest = meta.get("abgeloest_bei")
        stand = abgeloest if isinstance(abgeloest, int) and abgeloest > meta["stand"] else meta["stand"]
        ziele[index] = (name, version, _mit_nachlauf(int(stand), meta))
    return ziele


def nachholen(
    es: Any,
    *,
    version: int = ABBILDUNG_NEU,
    indizes: Iterable[str] | None = None,
    alive: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """
    Ereignisse seit dem Aufbau in die (noch nicht live gestellten) Indizes der Abbildung ``version`` nachholen; dazu
    den ausstehenden Nachlauf eines Wechsels, der danach scheiterte (``_meta.nachlauf_ab`` im live gestellten Index).
    """
    gewaehlt = _auswahl(indizes)
    belegt = belegung(es, tuple(gewaehlt))
    offen = [index for index in gewaehlt if belegt[index].physisch != physical_name(index, version)]
    ausstehend = _ausstehende(belegt, gewaehlt)
    # Zuerst der Nachlauf des live gestellten Index (je Index ein Ziel je Durchgang)
    nachlauf = _nachholen_in(es, ausstehend, alive=alive) if ausstehend else None
    ergebnis = _nachholen_in(es, _aufgebaute(es, version, offen, ganz=False), alive=alive)
    if nachlauf is not None:
        ergebnis["nachlauf"] = nachlauf
    return ergebnis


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
            and not self.aelter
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


def _klonen(es: Any, index: str, quelle: str, version: int, angelegt: dict[str, str]) -> str:
    """
    Klont den Index ohne Alias (schreibgesperrt) nach ``<index>_v<version>`` (gleiche Abbildung, harte Links). Der Klon
    steht schon vor dem Aufruf in ``angelegt``: Scheitert danach etwas, auch das Warten auf ihn, räumt ``_aufraeumen``
    ihn weg, statt dass er die Wiederholung blockiert.
    """
    ziel = physical_name(index, version)
    if es.indices.exists(index=ziel):
        raise UmbauError(f"{ziel} existiert schon; für den Rückweg wird {quelle} dorthin geklont. Erst prüfen/löschen")
    angelegt[index] = ziel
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
    nicht), den Klon dieses Versuchs löschen (sonst scheitert die Wiederholung an ihm) und die Sperre lösen. Ist der
    Wechsel doch geschehen (Antwort verloren), bleibt der Klon als Rückweg stehen.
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


def _kennungen(es: Any, ziele: Mapping[str, tuple[str, int, int]]) -> dict[str, Any]:
    """Kennung des Aufbaus (``_meta.aufbau_id``) je Zielindex; ältere Indizes ohne sie: ``None``."""
    return {index: _meta(es, ziel[0]).get("aufbau_id") for index, ziel in ziele.items()}


def _ziele_unveraendert(vorher: Mapping[str, Any], jetzt: Mapping[str, Any]) -> None:
    """Unter der Sperre: Steht unter jedem Zielnamen noch der geprüfte Aufbau? Sonst hat ``aufbauen --neu`` ihn ersetzt."""
    for index, kennung in vorher.items():
        if jetzt.get(index) != kennung:
            raise UmbauError(f"Das Ziel für {index} wurde seit der Prüfung neu aufgebaut oder ersetzt; wiederholen")


def _unveraendert(es: Any, belegt: Mapping[str, Belegung], indizes: list[str]) -> None:
    """Unter der Sperre: Liegt hinter den Namen noch derselbe Index wie beim Lesen? Sonst hat ein anderer Schritt sie umgelegt."""
    jetzt = belegung(es, tuple(indizes))
    for index in indizes:
        if (jetzt[index].physisch, jetzt[index].alias) != (belegt[index].physisch, belegt[index].alias):
            raise UmbauError(f"Hinter {index} liegt inzwischen {jetzt[index].physisch or 'kein Index'}; wiederholen")


def _nur_nachlauf(
    es: Any, version: int, ausstehend: Mapping[str, tuple[str, int, int]], alive: Callable[[], None] | None
) -> Wechsel:
    """Die Namen liegen schon richtig, aber der Nachlauf eines früheren Wechsels steht aus: ihn abschließen."""
    logger.warning("Suchindex-Umbau: Nachlauf nach dem Wechsel abschließen (%s)", ", ".join(ausstehend))
    wechsel = Wechsel(version=version)
    wechsel.nachholen_nachher = _nachholen_in(es, ausstehend, alive=alive)
    return wechsel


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
    weiter. Nach dem Wechsel holt ein zweites Nachholen nach, was das Abonnement um den Wechsel herum schrieb. Scheitert
    es, schließt ein erneuter Aufruf es ab (``_meta.nachlauf_ab``).
    """
    _vorbereiten_ohne_abonnement(ohne_abonnement)
    gewaehlt = _auswahl(indizes)
    belegt = belegung(es, tuple(gewaehlt))
    offen = [index for index in gewaehlt if belegt[index].physisch != physical_name(index, version)]
    ausstehend = _ausstehende(belegt, [index for index in gewaehlt if index not in offen])
    if not offen:
        if ausstehend:
            return _nur_nachlauf(es, version, ausstehend, alive)
        raise UmbauError(f"Alle gewählten Indizes stehen schon auf der Abbildung {version}")
    ziele = _aufgebaute(es, version, offen, ganz=True)
    kennungen = _kennungen(es, ziele)
    wechsel = Wechsel(version=version)
    wechsel.nachholen_vorher = _nachholen_in(es, ziele, alive=alive)

    ohne_alias = [index for index in offen if belegt[index].physisch is not None and not belegt[index].alias]
    for index in ohne_alias:
        if belegt[index].abbildung == version:
            raise UmbauError(f"{index} hat schon die Abbildung {version}, aber keinen Alias; von Hand prüfen")
    gesperrt: list[str] = []
    von = 0
    with _sperre():
        _unveraendert(es, belegt, offen)
        # Auch das Ziel: fertig, ganz und noch derselbe Aufbau wie bei der Prüfung (sonst ``aufbauen --neu`` dazwischen)
        _ziele_unveraendert(kennungen, _kennungen(es, _aufgebaute(es, version, offen, ganz=True)))
        try:
            for index in ohne_alias:
                _schreibsperre(es, index, an=True)
                gesperrt.append(index)
            # Nach der Sperre steht alles bis zum Cursor im alten Index; danach schreibt niemand mehr hinein
            wechsel.cursor = cursor()
            # Nach dem Wechsel nachholen: was das Abonnement nach dem ersten Nachholen nur in den alten Index schrieb
            # (bis zum Cursor) und was es um den Wechsel herum noch in alter Abbildung schrieb (danach)
            von = int(wechsel.nachholen_vorher.get("bis") or 0)
            if wechsel.cursor is not None:
                von = min(von, wechsel.cursor)
            for index in ohne_alias:
                _schreibsperre(es, _klonen(es, index, index, belegt[index].abbildung, wechsel.klone), an=False)
            # Alles, was zum Wechsel gehört, steht vor ihm fest; danach bleibt nur der Nachlauf, den eine Wiederholung
            # abschließt. ``abgeloest_bei`` zählt erst, wenn der Index nicht mehr live ist
            for index in offen:
                verlassen = wechsel.klone.get(index, belegt[index].physisch)
                if verlassen is not None:
                    meta_setzen(
                        es,
                        verlassen,
                        abbildung=belegt[index].abbildung,
                        abgeloest_bei=wechsel.cursor,
                        aufbau="fertig",
                    )
                meta_setzen(es, ziele[index][0], **{NACHLAUF: von})
            aktionen: list[dict[str, Any]] = []
            for index in offen:
                aktionen.extend(_aktionen(index, belegt[index], ziele[index][0]))
            es.indices.update_aliases(actions=aktionen)
        except Exception:
            _aufraeumen(es, gesperrt, wechsel.klone)
            raise
    for index in offen:
        wechsel.indizes[index] = (belegt[index].physisch, ziele[index][0])
    logger.warning("Suchindex-Umbau: Namen auf Abbildung %s umgestellt (%s)", version, ", ".join(offen))
    nachher = {index: (name, abb, von) for index, (name, abb, _) in ziele.items()}
    wechsel.nachholen_nachher = _nachholen_in(es, {**nachher, **ausstehend}, alive=alive)
    return wechsel


def _rueckwege(es: Any, auf: int, indizes: Iterable[str]) -> dict[str, tuple[str, int, int]]:
    """Die Ziele eines Rückwegs (Index → (Name, Abbildung, Nachholen ab)): ganz, fertig, mit Stand."""
    ziele: dict[str, tuple[str, int, int]] = {}
    for index in indizes:
        name = physical_name(index, auf)
        if not es.indices.exists(index=name):
            raise UmbauError(f"{name} fehlt; Rückweg nicht möglich")
        meta = _meta(es, name)
        if meta.get("kommunen"):
            raise UmbauError(f"{name} enthält nur einen Teil der Kommunen; ohne --kommune neu aufbauen")
        if meta.get("aufbau") not in (None, "fertig"):
            raise UmbauError(f"{name} ist nicht fertig aufgebaut (aufbau={meta.get('aufbau')}); neu aufbauen")
        # Wie bei ``_aufgebaute``: Hat ``nachholen`` den Index nach seinem Wechsel weitergeführt, gilt dessen Stand
        bestaetigt = [wert for wert in (meta.get("abgeloest_bei"), meta.get("stand")) if isinstance(wert, int)]
        if not bestaetigt:
            raise UmbauError(f"{name} nennt keinen Stand (_meta.abgeloest_bei); neu aufbauen statt zurückstellen")
        ziele[index] = (name, auf, _mit_nachlauf(max(bestaetigt), meta))
    return ziele


def zurueck(
    es: Any,
    *,
    auf: int = ABBILDUNG_ALT,
    indizes: Iterable[str] | None = None,
    alive: Callable[[], None] | None = None,
) -> Wechsel:
    """
    Legt die Namen wieder auf die Indizes der Abbildung ``auf`` (Standard 2) und holt nach, was sie seit dem Wechsel
    verpasst haben (ab ``_meta.abgeloest_bei``). Wie beim Umstellen nur auf einen ganzen, fertigen Bestand; scheitert
    der Nachlauf, schließt ein erneuter Aufruf ihn ab.
    """
    gewaehlt = _auswahl(indizes)
    belegt = belegung(es, tuple(gewaehlt))
    offen = [index for index in gewaehlt if belegt[index].physisch != physical_name(index, auf)]
    ausstehend = _ausstehende(belegt, [index for index in gewaehlt if index not in offen])
    if not offen:
        if ausstehend:
            return _nur_nachlauf(es, auf, ausstehend, alive)
        raise UmbauError(f"Alle gewählten Indizes stehen schon auf der Abbildung {auf}")
    for index in offen:
        if not belegt[index].alias:
            raise UmbauError(f"{index} hat keinen Alias; es gibt keinen Rückweg")
    ziele = _rueckwege(es, auf, offen)
    kennungen = _kennungen(es, ziele)
    if not journal_reicht(min(ziel[2] for ziel in ziele.values())):
        raise JournalLueckeError("Ereignisse seit dem Wechsel stehen nicht mehr im Journal; neu aufbauen")
    wechsel = Wechsel(version=auf)
    with _sperre():
        _unveraendert(es, belegt, offen)
        # Auch das Ziel: ganz, fertig und noch derselbe Index wie bei der Prüfung
        frisch = _rueckwege(es, auf, offen)
        _ziele_unveraendert(kennungen, _kennungen(es, frisch))
        # Und das Journal: Hat die Aufbewahrung die Grenze seit der Prüfung vorgeschoben, bleibt der Name, wo er ist
        if not journal_reicht(min(ziel[2] for ziel in frisch.values())):
            raise JournalLueckeError("Ereignisse seit dem Wechsel stehen nicht mehr im Journal; neu aufbauen")
        wechsel.cursor = cursor()
        # Wie beim Umstellen: alles vor dem Wechsel festhalten, danach bleibt nur der Nachlauf
        for index in offen:
            vorher = belegt[index].physisch
            if vorher is not None:
                meta_setzen(es, vorher, abgeloest_bei=wechsel.cursor)
            meta_setzen(es, ziele[index][0], **{NACHLAUF: ziele[index][2]})
        aktionen: list[dict[str, Any]] = []
        for index in offen:
            aktionen.extend(_aktionen(index, belegt[index], ziele[index][0]))
        es.indices.update_aliases(actions=aktionen)
    for index in offen:
        wechsel.indizes[index] = (belegt[index].physisch, ziele[index][0])
    logger.warning("Suchindex-Umbau: Namen zurück auf Abbildung %s (%s)", auf, ", ".join(offen))
    wechsel.nachholen_nachher = _nachholen_in(es, {**ziele, **ausstehend}, alive=alive)
    return wechsel


def loeschen(es: Any, *, version: int, indizes: Iterable[str] | None = None, abgebrochen: bool = False) -> list[str]:
    """
    Löscht die Indizes ``<index>_v<version>``, die nicht live sind; gibt die gelöschten zurück. Einen gerade laufenden
    Aufbau nur mit ``abgebrochen`` (siehe ``_laufender_aufbau``).
    """
    gewaehlt = _auswahl(indizes)
    geloescht: list[str] = []
    # Unter der Sperre: Kein ``zurueck`` legt einen Namen zwischen Prüfung und Löschen auf einen dieser Indizes
    with _sperre():
        belegt = belegung(es, tuple(gewaehlt))
        for index in gewaehlt:
            if belegt[index].physisch == physical_name(index, version):
                raise UmbauError(f"{physical_name(index, version)} ist live und wird nicht gelöscht")
            if es.indices.exists(index=physical_name(index, version)):
                _laufender_aufbau(es, physical_name(index, version), abgebrochen=abgebrochen)
        for index in gewaehlt:
            name = physical_name(index, version)
            if es.indices.exists(index=name):
                es.indices.delete(index=name)
                geloescht.append(name)
    return geloescht
