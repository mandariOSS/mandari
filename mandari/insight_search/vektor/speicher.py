# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vektoren der Abschnitte in PostgreSQL mit pgvector (Issue #1694, ``docs/adr/20261203-vektorsuche.md``).

Die Spalte ``suche_abschnitt.vektor`` ist ``halfvec(VEKTOR_DIMENSIONEN)`` (2 Byte je Dimension). Daneben steht die
gespeicherte Spalte ``bits`` mit den **Vorzeichen-Bits** (``binary_quantize``, 128 Byte bei 1024 Dimensionen) und darauf
ein HNSW-Index. Gesucht wird über die Bits (Hamming), nachsortiert über den vollen Vektor: Der Index bleibt klein
genug für den Arbeitsspeicher, die Nachsortierung von ``KANDIDATEN`` Abschnitten holt die Genauigkeit zurück (Messung in
der ADR: Recall@10 0,997 mit bge-m3). Weil die Bits im Tabellenblock stehen, kann PostgreSQL für eine
kleine Kommune auch ohne Index alle ihre Abschnitte exakt vergleichen, ohne die Vektoren zu lesen. Sichtbarkeit und
Kommune filtern in derselben Abfrage (``hnsw.iterative_scan``): Ein Abschnitt, den die Anfrage nicht sehen darf, kommt
nie aus der Datenbank.

Eine Kommune kann einen eigenen Index bekommen (``index_der_kommune``, Epic #2040): Der gemeinsame liefert die nächsten
Abschnitte aller Kommunen und siebt danach, bei wenigen Prozent Anteil bleiben so nur wenige Kandidaten übrig.

Ohne PostgreSQL oder ohne Erweiterung ist ``verfuegbar()`` falsch; alle Aufrufer fallen dann auf Wörter zurück.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from django.conf import settings
from django.db import connection, transaction

logger = logging.getLogger(__name__)

TABELLE: Final = "suche_abschnitt"
INDEX: Final = "suche_abschnitt_bits"
#: Kandidaten aus dem Index je Anfrage, bevor nach dem vollen Vektor sortiert wird
KANDIDATEN: Final = 400
#: So lange gilt ein festgestelltes ``verfuegbar()`` (Sekunden); danach wird neu geprüft
_PRUEFABSTAND: Final = 300.0

_lock = threading.Lock()
_verfuegbar: tuple[float, bool] | None = None


def dimensionen() -> int:
    return int(settings.VEKTOR_DIMENSIONEN)


def einrichten(cursor: Any) -> list[str]:
    """
    Erweiterung, Spalte und Index anlegen, soweit sie fehlen; gibt die ausgeführten Schritte zurück.

    Leer, wenn der Server pgvector nicht anbietet. Wirft ``DatabaseError``, wenn die Rolle die Erweiterung nicht anlegen
    darf (``vector`` ist nicht „trusted“): Der Aufrufer entscheidet, ob das eine Warnung oder ein Fehler ist.
    """
    cursor.execute("SELECT installed_version FROM pg_available_extensions WHERE name = 'vector'")
    zeile = cursor.fetchone()
    if zeile is None:
        return []
    schritte: list[str] = []
    if zeile[0] is None:
        cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
        schritte.append("Erweiterung vector angelegt")
    n = dimensionen()
    cursor.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = %s AND column_name IN ('vektor', 'bits')",
        [TABELLE],
    )
    spalten = {zeile[0] for zeile in cursor.fetchall()}
    if "vektor" not in spalten:
        cursor.execute(f"ALTER TABLE {TABELLE} ADD COLUMN vektor halfvec({n})")
        schritte.append(f"Spalte vektor halfvec({n}) angelegt")
    if "bits" not in spalten:
        cursor.execute(
            f"ALTER TABLE {TABELLE} ADD COLUMN bits bit({n}) GENERATED ALWAYS AS (binary_quantize(vektor)::bit({n})) STORED"
        )
        schritte.append(f"Spalte bits bit({n}) angelegt")
    cursor.execute("SELECT 1 FROM pg_indexes WHERE indexname = %s", [INDEX])
    if cursor.fetchone() is None:
        cursor.execute(
            f"CREATE INDEX IF NOT EXISTS {INDEX} ON {TABELLE} USING hnsw (bits bit_hamming_ops) "
            "WITH (m = 16, ef_construction = 64)"
        )
        schritte.append("HNSW-Index über die Vorzeichen-Bits angelegt")
    vergessen()
    return schritte


def indexname(body_id: uuid.UUID) -> str:
    return f"{INDEX}_{body_id.hex}"


def index_der_kommune(cursor: Any, body_id: uuid.UUID) -> bool:
    """
    Eigener HNSW-Index über die Abschnitte einer Kommune, ohne die Tabelle zu sperren; ``False``, wenn es ihn gibt.

    Nur außerhalb einer Transaktion (``CONCURRENTLY``). Einen abgebrochenen, ungültigen Index baut der Aufruf neu.
    """
    name = indexname(body_id)
    cursor.execute(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = %s", [name]
    )
    zeile = cursor.fetchone()
    if zeile is not None and zeile[0]:
        return False
    if zeile is not None:
        cursor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    # Kennung aus uuid.UUID, also nur Hexziffern und Striche
    cursor.execute(
        f"CREATE INDEX CONCURRENTLY {name} ON {TABELLE} USING hnsw (bits bit_hamming_ops) "
        f"WITH (m = 16, ef_construction = 64) WHERE body_id = '{body_id}'::uuid"
    )
    return True


def vergessen() -> None:
    """Gemerkte Verfügbarkeit verwerfen (nach ``einrichten`` und in Tests)."""
    global _verfuegbar
    with _lock:
        _verfuegbar = None


def verfuegbar() -> bool:
    """Gibt es die Spalte ``bits`` (PostgreSQL mit pgvector, eingerichtet)? Fünf Minuten gemerkt."""
    global _verfuegbar
    if connection.vendor != "postgresql":
        return False
    with _lock:
        if _verfuegbar is not None and time.monotonic() - _verfuegbar[0] < _PRUEFABSTAND:
            return _verfuegbar[1]
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = 'bits'", [TABELLE]
        )
        ergebnis = cursor.fetchone() is not None
    with _lock:
        _verfuegbar = (time.monotonic(), ergebnis)
    return ergebnis


def als_text(vektor: Sequence[float]) -> str:
    """Vektor in der Textform von pgvector (``[0.1,0.2,…]``)."""
    return "[" + ",".join(f"{wert:.6g}" for wert in vektor) + "]"


def setze_vektoren(
    paare: Iterable[tuple[int, Sequence[float]]],
    modell: str,
    *,
    pruefsummen: Mapping[int, bytes] | None = None,
) -> int:
    """
    Vektoren zu Abschnitten schreiben und das Modell vermerken (``modell`` leer = ausstehend).

    Mit ``pruefsummen`` (Abschnitt → Prüfsumme des eingebetteten Textes) nur, wo der Abschnitt noch diesen Text hat:
    Hat ihn währenddessen ein anderer Lauf (Abonnement, Befehl) neu abgeglichen, bliebe sonst ein Vektor zum alten Text
    unter der neuen Prüfsumme stehen, und kein späterer Abgleich bettete ihn neu ein. Gibt die Zahl der geschriebenen
    Abschnitte zurück.
    """
    if pruefsummen is None:
        werte: list[tuple[Any, ...]] = [(kennung, als_text(vektor)) for kennung, vektor in paare]
        spalten, bedingung = "v(id, vektor)", ""
    else:
        werte = [(kennung, als_text(vektor), pruefsummen[kennung]) for kennung, vektor in paare]
        spalten, bedingung = "v(id, vektor, summe)", " AND a.pruefsumme = v.summe::bytea"
    if not werte:
        return 0
    platzhalter = ",".join(["(" + ", ".join(["%s"] * len(werte[0])) + ")"] * len(werte))
    parameter: list[Any] = [teil for eintrag in werte for teil in eintrag]
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {TABELLE} AS a SET vektor = v.vektor::halfvec, modell = %s, aktualisiert = now() "
            f"FROM (VALUES {platzhalter}) AS {spalten} WHERE a.id = v.id::bigint{bedingung}",
            [modell, *parameter],
        )
        return int(cursor.rowcount)


@dataclass(frozen=True)
class Fund:
    """Ein Abschnitt aus der Suche nach Bedeutung (Kosinus-Abstand: 0 gleich, 1 ohne Bezug, 2 gegensätzlich)."""

    id: int
    art: str
    objekt_id: uuid.UUID
    vorgang_id: uuid.UUID | None
    sitzung_id: uuid.UUID | None
    anfang: int
    ende: int
    abstand: float


def _sichtbar(body_ids: Sequence[str] | None, organisation_id: uuid.UUID | None) -> tuple[str, list[Any]]:
    """Bedingung für sichtbare Abschnitte: öffentlich (und der Organisation, wenn angegeben), je Kommune."""
    bedingungen = ["modell = %s"]
    parameter: list[Any] = [settings.VEKTOR_MODELL]
    if organisation_id is None:
        bedingungen.append("sichtbarkeit = 'oeffentlich'")
    else:
        bedingungen.append("(sichtbarkeit = 'oeffentlich' OR organisation_id = %s)")
        parameter.append(organisation_id)
    if body_ids is not None and len(body_ids) == 1:
        # Ein Vergleich statt ANY: So passt der eigene Index der Kommune (``index_der_kommune``)
        bedingungen.append("body_id = %s::uuid")
        parameter.append(str(body_ids[0]))
    elif body_ids is not None:
        bedingungen.append("body_id = ANY(%s::uuid[])")
        parameter.append([str(kennung) for kennung in body_ids])
    return " AND ".join(bedingungen), parameter


def suche(
    vektor: Sequence[float],
    *,
    body_ids: Sequence[str] | None = None,
    organisation_id: uuid.UUID | None = None,
    arten: Sequence[str] | None = None,
    datum_von: str | None = None,
    datum_bis: str | None = None,
    ohne_vorgang: uuid.UUID | None = None,
    limit: int = 100,
    max_abstand: float = 1.0,
) -> list[Fund]:
    """
    Die ``limit`` nächsten sichtbaren Abschnitte zu ``vektor``, nach Abstand.

    ``body_ids`` (Kommunen, ``None`` = alle), ``organisation_id`` (Work: zusätzlich deren eigene Abschnitte),
    ``arten`` (``vorgang``, ``sitzung``, ``top``, ``datei``), Zeitraum über ``datum`` (ISO) und ``ohne_vorgang`` filtern in
    derselben Abfrage. Die Vorauswahl über die Vorzeichen-Bits liefert ``KANDIDATEN`` Abschnitte (bei Filtern sucht
    der Index weiter, bis genug passen), sortiert wird danach über den vollen Vektor.
    """
    bedingung, parameter = _sichtbar(body_ids, organisation_id)
    if arten:
        bedingung += " AND art = ANY(%s)"
        parameter.append(list(arten))
    if datum_von:
        bedingung += " AND datum >= %s"
        parameter.append(datum_von)
    if datum_bis:
        bedingung += " AND datum <= %s"
        parameter.append(datum_bis)
    if ohne_vorgang is not None:
        bedingung += " AND (vorgang_id IS NULL OR vorgang_id <> %s)"
        parameter.append(ohne_vorgang)
    text = als_text(vektor)
    kandidaten = max(KANDIDATEN, limit * 2)
    sql = (
        "SELECT id, art, objekt_id, vorgang_id, sitzung_id, anfang, ende, abstand FROM ("
        f"  SELECT id, art, objekt_id, vorgang_id, sitzung_id, anfang, ende, vektor <=> %s::halfvec AS abstand"
        f"  FROM {TABELLE} WHERE vektor IS NOT NULL AND {bedingung}"
        f"  ORDER BY bits <~> binary_quantize(%s::halfvec)::bit({dimensionen()})"
        f"  LIMIT {int(kandidaten)}"
        ") kandidaten WHERE abstand <= %s ORDER BY abstand LIMIT %s"
    )
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL hnsw.ef_search = {int(min(1000, kandidaten))}")
        cursor.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        cursor.execute(sql, [text, *parameter, text, max_abstand, limit])
        zeilen = cursor.fetchall()
    return [
        Fund(
            id=int(z[0]),
            art=str(z[1]),
            objekt_id=_als_uuid(z[2]),
            vorgang_id=_als_uuid(z[3]) if z[3] else None,
            sitzung_id=_als_uuid(z[4]) if z[4] else None,
            anfang=int(z[5]),
            ende=int(z[6]),
            abstand=float(z[7]),
        )
        for z in zeilen
    ]


def _als_uuid(wert: Any) -> uuid.UUID:
    return wert if isinstance(wert, uuid.UUID) else uuid.UUID(str(wert))


def schwerpunkt_des_vorgangs(vorgang_id: uuid.UUID, *, abschnitte: int = 6) -> list[float] | None:
    """
    Mittlere Richtung eines Vorgangs: Titel und die ersten Abschnitte seiner Dateien (normiert), für „Ähnliche
    Vorgänge“. ``None``, wenn der Vorgang noch keine Einbettung hat. Tagesordnungspunkte zählen nicht mit: Ihre
    Abschnitte nennen die Vorlage nur und tragen sonst Sitzung und Gremium bei.
    """
    sql = (
        "SELECT avg(vektor::vector)::text FROM ("
        f"  SELECT vektor FROM {TABELLE} WHERE vorgang_id = %s AND vektor IS NOT NULL AND modell = %s"
        "   AND sichtbarkeit = 'oeffentlich' AND art IN ('vorgang', 'datei') ORDER BY (art = 'vorgang') DESC, nummer LIMIT %s"
        ") teil"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, [vorgang_id, settings.VEKTOR_MODELL, abschnitte])
        zeile = cursor.fetchone()
    if not zeile or not zeile[0]:
        return None
    werte = [float(teil) for teil in str(zeile[0]).strip("[]").split(",") if teil]
    laenge = sum(w * w for w in werte) ** 0.5
    return [w / laenge for w in werte] if laenge else None


def stand_der_kommune(body_id: Any) -> tuple[int, int]:
    """Abschnitte einer Kommune und davon noch ohne Vektor (Admin des Kommunenportals)."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT count(*), count(*) FILTER (WHERE modell = '') FROM {TABELLE} WHERE body_id = %s", [body_id]
        )
        gesamt, offen = cursor.fetchone()
    return int(gesamt), int(offen)


def kennzahlen() -> dict[str, Any]:
    """Abschnitte je Art und Zustand, Größe auf der Platte (für ``vektorindex status``)."""
    ergebnis: dict[str, Any] = {"verfuegbar": verfuegbar()}
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT art, count(*), count(*) FILTER (WHERE modell = '') FROM {TABELLE} GROUP BY art ORDER BY art"
        )
        ergebnis["arten"] = {art: {"abschnitte": n, "ausstehend": offen} for art, n, offen in cursor.fetchall()}
        if connection.vendor == "postgresql":
            cursor.execute("SELECT pg_total_relation_size(%s), pg_indexes_size(%s)", [TABELLE, TABELLE])
            gesamt, indizes = cursor.fetchone()
            ergebnis["mb_gesamt"] = round(int(gesamt) / 2**20)
            ergebnis["mb_indizes"] = round(int(indizes) / 2**20)
    return ergebnis
