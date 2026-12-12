# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Die teuersten SQL-Abfragen aus ``pg_stat_statements`` auswerten (Issue #1113, Teil 3).

Nur lesend. ``manage.py teure_abfragen`` zeigt die Abfragen der eigenen Datenbank nach Gesamtzeit, mittlerer Zeit,
Aufrufen oder gelesenen Blöcken, legt auf Wunsch einen Stand als JSON ab und vergleicht zwei Stände, etwa vor und nach
einem Deploy. Die Abfragen sind von PostgreSQL normalisiert (Werte als ``$1``, ``$2``), enthalten also keine Daten.
Voraussetzung und Einrichtung: DEPLOYMENT.md, Abschnitt „Teuerste Abfragen (pg_stat_statements)“.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

#: Sortierung → Spalte von pg_stat_statements (feste Liste, nie aus der Eingabe in das SQL)
SORTIERUNG = {
    "gesamt": "total_exec_time",
    "mittel": "mean_exec_time",
    "aufrufe": "calls",
    "gelesen": "shared_blks_read",
}

#: Je ``queryid`` zusammengefasst: pg_stat_statements führt eine Abfrageform je Datenbankrolle (und oberster Ebene)
#: getrennt; mit mehreren Rollen überschrieben sich die Einträge sonst im Vergleich. ORDER BY nennt die Ausgabespalte.
ABFRAGE = """
SELECT queryid,
       sum(calls) AS calls,
       sum(total_exec_time) AS total_exec_time,
       coalesce(sum(total_exec_time) / nullif(sum(calls), 0), 0) AS mean_exec_time,
       sum(rows) AS rows,
       sum(shared_blks_hit) AS shared_blks_hit,
       sum(shared_blks_read) AS shared_blks_read,
       min(query) AS query
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
  AND queryid IS NOT NULL
GROUP BY queryid
ORDER BY {spalte} DESC
"""

#: Seit wann die Statistik zählt (ab PostgreSQL 14)
ZURUECKGESETZT = "SELECT stats_reset FROM pg_stat_statements_info"


@dataclass(frozen=True)
class Abfrage:
    queryid: int
    aufrufe: int
    gesamt_ms: float
    mittel_ms: float
    zeilen: int
    bloecke_treffer: int
    bloecke_gelesen: int
    text: str

    @classmethod
    def aus_zeile(cls, zeile: tuple[Any, ...]) -> Abfrage:
        queryid, calls, total, mean, rows, hit, read, query = zeile
        return cls(
            queryid=int(queryid),
            aufrufe=int(calls),
            gesamt_ms=float(total),
            mittel_ms=float(mean),
            zeilen=int(rows),
            bloecke_treffer=int(hit),
            bloecke_gelesen=int(read),
            text=" ".join(str(query).split()),
        )

    @property
    def trefferquote(self) -> float | None:
        """Anteil der Blöcke aus dem Puffer von PostgreSQL in Prozent (niedrig: liest viel von der Platte)."""
        summe = self.bloecke_treffer + self.bloecke_gelesen
        return 100 * self.bloecke_treffer / summe if summe else None


@dataclass(frozen=True)
class Stand:
    """Alle Abfragen der Datenbank zu einem Zeitpunkt, sortiert wie abgefragt."""

    zeitpunkt: str
    datenbank: str
    seit: str | None
    abfragen: list[Abfrage]

    def als_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=1) + "\n"

    @classmethod
    def aus_json(cls, pfad: Path) -> Stand:
        daten = json.loads(pfad.read_text(encoding="utf-8"))
        return cls(
            zeitpunkt=str(daten["zeitpunkt"]),
            datenbank=str(daten["datenbank"]),
            seit=daten.get("seit"),
            abfragen=[Abfrage(**eintrag) for eintrag in daten["abfragen"]],
        )


def lesen(connection: Any, sortierung: str, jetzt: datetime) -> Stand:
    """Alle Abfragen der eigenen Datenbank; ``connection`` ist eine Django-Verbindung zu PostgreSQL."""
    spalte = SORTIERUNG[sortierung]
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        datenbank = str(cursor.fetchone()[0])
        cursor.execute(ABFRAGE.format(spalte=spalte))
        abfragen = [Abfrage.aus_zeile(tuple(zeile)) for zeile in cursor.fetchall()]
    return Stand(zeitpunkt=jetzt.isoformat(), datenbank=datenbank, seit=_seit(connection), abfragen=abfragen)


def _seit(connection: Any) -> str | None:
    from django.db import DatabaseError, transaction

    try:
        with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
            cursor.execute(ZURUECKGESETZT)
            zeile = cursor.fetchone()
    except DatabaseError:  # PostgreSQL vor 14: keine Angabe, die Auswertung geht trotzdem
        return None
    return zeile[0].isoformat() if zeile and zeile[0] else None


def _zahl(wert: float, stellen: int = 1) -> str:
    return f"{wert:,.{stellen}f}".replace(",", " ").replace(".", ",")


def tabelle(stand: Stand, anzahl: int, breite: int = 120) -> str:
    """Die ersten ``anzahl`` Abfragen als Markdown-Tabelle, mit dem Anteil an der Gesamtzeit aller Abfragen."""
    summe = sum(a.gesamt_ms for a in stand.abfragen) or 1.0
    zeilen = [
        f"Datenbank {stand.datenbank}, Stand {stand.zeitpunkt}, gezählt seit {stand.seit or 'unbekannt'}",
        "",
        "| # | Gesamt s | Anteil % | Aufrufe | Mittel ms | Blöcke gelesen | Puffer % | queryid | Abfrage |",
        "|---|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for rang, a in enumerate(stand.abfragen[:anzahl], start=1):
        quote = "–" if a.trefferquote is None else _zahl(a.trefferquote)
        text = a.text if len(a.text) <= breite else a.text[: breite - 1] + "…"
        zeilen.append(
            f"| {rang} | {_zahl(a.gesamt_ms / 1000)} | {_zahl(100 * a.gesamt_ms / summe)} | {_zahl(a.aufrufe, 0)} "
            f"| {_zahl(a.mittel_ms, 2)} | {_zahl(a.bloecke_gelesen, 0)} | {quote} | {a.queryid} "
            f"| `{text.replace('|', '¦').replace('`', '´')}` |"
        )
    return "\n".join(zeilen) + "\n"


@dataclass(frozen=True)
class Veraenderung:
    abfrage: Abfrage
    aufrufe: int
    gesamt_ms: float
    #: mittlere Zeit im Zeitraum zwischen beiden Ständen; None ohne Aufrufe dazwischen
    mittel_ms: float | None
    #: mittlere Zeit im alten Stand; None, wenn die Abfrage dort fehlt
    mittel_vorher_ms: float | None


def vergleichen(alt: Stand, neu: Stand) -> tuple[list[Veraenderung], bool]:
    """Zuwachs je Abfrage von ``alt`` nach ``neu`` in der Reihenfolge der Zeit im Zeitraum.

    Zurückgesetzt ist die Statistik, wenn PostgreSQL einen anderen Zeitpunkt des Zurücksetzens nennt (ab Version 14);
    dann gilt der neue Stand allein, und der zweite Rückgabewert sagt das. Ohne diese Angabe gilt sie als
    zurückgesetzt, wenn die gemeinsamen Abfragen zusammen weniger Aufrufe haben als vorher. Hat eine einzelne Abfrage
    weniger Aufrufe als vorher, hat PostgreSQL ihren Eintrag verdrängt (``pg_stat_statements.max``) und neu begonnen:
    Sie zählt im Zeitraum mit ihrem neuen Stand.
    """
    vorher = {a.queryid: a for a in alt.abfragen}
    if alt.seit and neu.seit:
        zurueckgesetzt = alt.seit != neu.seit
    else:
        gemeinsam = [a for a in neu.abfragen if a.queryid in vorher]
        zurueckgesetzt = sum(a.aufrufe for a in gemeinsam) < sum(vorher[a.queryid].aufrufe for a in gemeinsam)
    ergebnis = []
    for a in neu.abfragen:
        b = None if zurueckgesetzt else vorher.get(a.queryid)
        if b is not None and a.aufrufe < b.aufrufe:
            b = None  # verdrängt und neu begonnen
        aufrufe = a.aufrufe - (b.aufrufe if b else 0)
        gesamt = a.gesamt_ms - (b.gesamt_ms if b else 0.0)
        ergebnis.append(
            Veraenderung(
                abfrage=a,
                aufrufe=aufrufe,
                gesamt_ms=gesamt,
                mittel_ms=gesamt / aufrufe if aufrufe > 0 else None,
                mittel_vorher_ms=vorher[a.queryid].mittel_ms if a.queryid in vorher else None,
            )
        )
    ergebnis.sort(key=lambda v: v.gesamt_ms, reverse=True)
    return ergebnis, zurueckgesetzt


def vergleichstabelle(alt: Stand, neu: Stand, anzahl: int, breite: int = 100) -> str:
    """Die Abfragen mit der meisten Zeit zwischen beiden Ständen, mit mittlerer Zeit vorher und im Zeitraum."""
    veraenderungen, zurueckgesetzt = vergleichen(alt, neu)
    zeilen = [f"Zeitraum {alt.zeitpunkt} bis {neu.zeitpunkt}, Datenbank {neu.datenbank}"]
    if zurueckgesetzt:
        zeilen.append("Die Statistik wurde dazwischen zurückgesetzt: Werte seit dem Zurücksetzen.")
    zeilen += [
        "",
        "| # | Gesamt s im Zeitraum | Aufrufe im Zeitraum | Mittel ms vorher | Mittel ms im Zeitraum | queryid | Abfrage |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for rang, v in enumerate(veraenderungen[:anzahl], start=1):
        vorher = "neu" if v.mittel_vorher_ms is None else _zahl(v.mittel_vorher_ms, 2)
        jetzt = "–" if v.mittel_ms is None else _zahl(v.mittel_ms, 2)
        text = v.abfrage.text if len(v.abfrage.text) <= breite else v.abfrage.text[: breite - 1] + "…"
        zeilen.append(
            f"| {rang} | {_zahl(v.gesamt_ms / 1000)} | {_zahl(v.aufrufe, 0)} | {vorher} | {jetzt} "
            f"| {v.abfrage.queryid} | `{text.replace('|', '¦').replace('`', '´')}` |"
        )
    return "\n".join(zeilen) + "\n"
