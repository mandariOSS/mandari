# SPDX-License-Identifier: AGPL-3.0-or-later
"""Zählung und Kreis-Erkennung beim seitenweisen Lesen einer OParl-Liste (``OParlClient.fetch_list``)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

#: Zählungen ganz gelesener Listen in ``OParlSource.sync_config`` (Adresse der Liste -> Eintrag,
#: ``src/sync/datenabgleich.py``)
LIST_COUNTS_KEY = "listenzaehlung"
#: So viele Seiten in Folge dürfen nur schon gelieferte Einträge tragen, wenn die Liste ihre Objekte je Verwendung
#: nennt (``ListTally``); danach gilt sie als Liste im Kreis
MAX_REPEATED_USE_PAGES = 500
#: Zeitstempel, die beim Vergleich von Einträgen mit Platzhalter-Kennung nicht zählen (``page_keys``)
_STAMP_FIELDS = frozenset({"created", "modified"})


def page_keys(items: list[Any]) -> frozenset[str]:
    """
    Schlüssel der Einträge einer Seite für die Kreis-Erkennung (Issue #1088): die Kennung (``id``).

    Trägt eine Kennung auf einer Seite verschiedene Einträge, benennt sie kein Objekt, sondern ist ein Platzhalter: Die
    Stadt Münster liefert gelöschte Beratungen als ``…/consultations/0`` (Vorlage ``vo/0``, Sitzung ``0``), oft
    seitenweise. Solche Einträge zählen über ihren Inhalt; sonst sähe jede dieser Seiten wie eine Wiederholung der
    vorigen aus, und die Liste bräche ab, obwohl jede Seite neue Einträge bringt. Gleiche Kopien eines Eintrags
    zählen weiter als seine Kennung: Liefert die Quelle abwechselnd ``[A]`` und ``[A, A]``, ist das eine
    Wiederholung. Wiederholt die Quelle Platzhalter wörtlich, gleicht auch der Inhalt, und die Erkennung greift wie
    bisher. ``created`` und ``modified`` zählen dabei nicht: Manche Quellen stempeln sie mit dem Zeitpunkt des Abrufs
    (more! rubin, Issue #122), eine Wiederholung sähe sonst jedes Mal neu aus. Einträge ohne Kennung zählen nicht.
    """
    contents: dict[str, set[str]] = {}
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            content = {name: value for name, value in item.items() if name not in _STAMP_FIELDS}
            canonical = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
            contents.setdefault(item["id"], set()).add(hashlib.sha256(canonical.encode("utf-8")).hexdigest())
    keys: set[str] = set()
    for item_id, digests in contents.items():
        if len(digests) == 1:
            keys.add(item_id)
        else:
            keys.update(f"inhalt:{digest}" for digest in digests)
    return frozenset(keys)


@dataclass(frozen=True)
class ListCount:
    """Zählung einer ganz und ohne Filter gelesenen Liste (``OParlClient.list_counts``)."""

    #: Gelieferte Einträge ohne Löschmarken, Wiederholungen mitgezählt
    entries: int
    #: Verschiedene Objekte darunter (nach Kennung)
    distinct: int
    #: ``pagination.totalElements`` der letzten Seite, falls die Quelle es nennt
    total: int | None = None


class ListTally:
    """
    Zählt beim Lesen einer Liste ihre Einträge und erkennt eine Liste im Kreis (Issue #1088).

    **Im Kreis.** Beachtet eine Quelle den Seitenparameter nicht (OWL-IT), liefert jede Folgeseite dieselben Einträge
    unter neuer Adresse: ``circular`` ist wahr, sobald zwei Seiten in Folge keinen Schlüssel (``page_keys``) bringen,
    der nicht schon auf ihrer vorigen Seite stand.

    **Je Verwendung.** SessionNet nennt in der Ortsliste (Köln, Münster, Hilden, Neuss) jeden Ort einmal je Sitzung,
    nach Orten sortiert: Auf den Ratssaal entfallen viele volle Seiten hintereinander mit demselben Eintrag, danach
    kommen wieder neue Orte (Neuss: Seiten 3 und 4 ohne neuen Ort, auf den Seiten 5 bis 9 noch 693). Eine Seite mit
    mehrfachen Einträgen zählt deshalb nicht als Wiederholung, solange alle Seiten gleich lang sind (kürzer ist nur die
    letzte), außer sie gleicht der ersten Seite und die nennt verschiedene Objekte. Damit auch ein Kreis aus solchen
    Seiten endet, sind höchstens ``MAX_REPEATED_USE_PAGES`` in Folge ohne neues Objekt erlaubt.

    **Einträge und Objekte.** Ebenso nennt more! rubin (OParl 1.0) eine Vorlage einmal je Beratung: Darmstadt 20.894
    Einträge für 7.404 Vorlagen. ``totalElements`` zählt Einträge, für den Vergleich mit dem Bestand zählen die Objekte
    (``count``, ``src/sync/datenabgleich.py``).

    Gemerkt werden nur Prüfsummen der Schlüssel, etwa 100 Byte je Objekt, und nur für die Dauer der Liste.
    """

    def __init__(self) -> None:
        self.entries = 0
        self.distinct = 0
        self.total: int | None = None
        self._seen: set[int] = set()
        self._first_page: tuple[str, ...] = ()
        self._same_length = True
        self._previous: frozenset[str] = frozenset()
        self._stale_pages = 0
        self._pages_without_new = 0

    def add(self, items: list[Any], pagination: Any = None) -> None:
        """Eine gelesene Seite zählen. Seiten ohne Kennungen ändern nichts an der Kreis-Erkennung."""
        total = pagination.get("totalElements") if isinstance(pagination, dict) else None
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
            self.total = total
        keys = page_keys(items)
        if not keys:
            return
        ids = tuple(item["id"] for item in items if isinstance(item, dict) and isinstance(item.get("id"), str))
        deleted = {item.get("id") for item in items if isinstance(item, dict) and item.get("deleted") is True}
        self.entries += sum(1 for item_id in ids if item_id not in deleted)
        # Kennungen und Schlüssel sind fast immer dasselbe; nur bei Platzhaltern kommen Schlüssel für den Inhalt dazu
        fresh = {key for key in keys.union(ids) if hash(key) not in self._seen}
        self._seen.update(hash(key) for key in fresh)
        self.distinct += len(fresh.intersection(ids) - deleted)
        self._pages_without_new = 0 if fresh else self._pages_without_new + 1

        first = self._first_page
        if not first:
            self._first_page = first = ids
        self._same_length = self._same_length and len(ids) == len(first)
        page_of_uses = self._same_length and len(keys) < len(ids) and not (ids == first and len(keys) > 1)
        if not keys <= self._previous:
            self._stale_pages = 0
        elif not page_of_uses:
            self._stale_pages += 1
        self._previous = keys

    @property
    def circular(self) -> bool:
        """Bringen die Folgeseiten immer dieselben Einträge? Nur von Belang, wenn die Quelle noch eine Seite nennt."""
        return self._stale_pages >= 2 or self._pages_without_new >= MAX_REPEATED_USE_PAGES

    def count(self) -> ListCount:
        return ListCount(self.entries, self.distinct, self.total)
