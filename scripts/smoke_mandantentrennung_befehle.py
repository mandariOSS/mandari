# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandantentrennung über alle Befehle der Schnittstelle (Issue #1883).

    python scripts/smoke_mandantentrennung_befehle.py [--bericht DATEI] [--nur TEXT …]

Aufbau wie ``smoke_mandantentrennung.py``: B ist die Demo mit Daten in fast jedem Bereich, A eine leere Fraktion und eine
leere Verwaltung in derselben Kommune, beide mit einem Konto, das alle Rechte hat.

Jeder für Work und Session freigegebene Befehl (``hub.commands.Exposure``) läuft mit den Beispielen seines Vertrags. Die
Kennungen darin ersetzt der Lauf durch Objekte von B: Er sendet zuerst zufällige Kennungen und liest an den Abfragen ab,
in welcher Tabelle der Befehl sie sucht. Eine Zuordnung von Hand braucht es dafür nicht, auch nicht für neue Befehle.

1. Gegenprobe: B sendet den Befehl in der eigenen Organisation. Gelingt er oder scheitert er erst am Stand des Objekts
   (409), kennt der Befehl die Objekte.
2. A sendet ihn in der eigenen Organisation mit den Objekten von B und in der Organisation von B. Er darf nichts
   schreiben, was ein Objekt von B nennt, und in der Organisation von B nie gelingen.
3. War die Gegenprobe erfolgreich, tauscht der Lauf je Feld das Objekt von B gegen eines von A (B hängt ein fremdes
   Mitglied an die eigene Aufgabe), auch in Feldern, die im Beispiel fehlen. Der Befehl schreibt nie etwas mit der
   fremden Kennung.

Alles läuft in Transaktionen, die danach zurückgerollt werden.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import uuid
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
parser.add_argument("--bericht", help="Ergebnis je Befehl als Textdatei")
parser.add_argument("--nur", help="nur Befehle, deren Name damit beginnt")
ARGS = parser.parse_args()

from _trennung_aufbau import (  # noqa: E402 – nach den Argumenten: Der Import baut die Datenbank auf
    BEREICHE,
    EIGENE_MODELLE,
    GEMEINSAM,
    GEMEINSAME_MODELLE,
    PFADE,
    Seite,
    User,
    admin_a,
    admin_b,
    bestand,
    gesuchte_modelle,
    mandant_a,
    mandant_b,
    zurueckgerollt,
    zusammengehoerig,
)
from django.db import connection  # noqa: E402
from django.db.models import Model  # noqa: E402
from django.test.utils import CaptureQueriesContext  # noqa: E402
from hub.commands import Command, CommandError, get_dispatcher  # noqa: E402
from hub.commands.channel import OBERFLAECHE, Channel, channel  # noqa: E402

UUID_WERT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
HEX_IM_SQL = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}", re.IGNORECASE)
#: Was ein Befehl neben den Fachdaten schreibt: Schlüssel und Quittung, Ereignisse, Prüfprotokoll
NEBENHER = re.compile(r'"(events_\w+|\w*audit\w*|\w*zugriff\w*|\w*access_?log\w*)"', re.IGNORECASE)
MANDANT_ART = {"work": "org", "session": "session"}
Pfad = tuple[Any, ...]


# =============================================================================
# Befehl senden und zurückrollen
# =============================================================================
@dataclass
class Ausgang:
    status: int
    grund: str
    lesend: list[str]
    schreibend: list[str]

    @property
    def gelungen(self) -> bool:
        return self.status < 300

    def nennt(self, kennungen: set[str]) -> str:
        """Erste schreibende Anweisung an Fachdaten, die eine der Kennungen (ohne Striche) enthält."""
        for sql in self.schreibend:
            if NEBENHER.search(sql.split("(")[0][:200]):
                continue
            if {t.replace("-", "").lower() for t in HEX_IM_SQL.findall(sql)} & kennungen:
                return sql
        return ""


#: Befehl und Meldung eines Serverfehlers: Ein abgestürzter Befehl prüft nichts und ist selbst ein Fehler
abstuerze: dict[str, str] = {}


def senden(name: str, version: int, inhalt: Any, konto: User, mandant: str) -> Ausgang:
    status, grund = 201, ""
    # Django merkt sich höchstens 9000 Abfragen; ist das Protokoll voll (nach dem Aufbau), kämen hier keine neuen an
    connection.queries_log.clear()
    with zurueckgerollt(), CaptureQueriesContext(connection) as abfragen:
        try:
            with channel(Channel(OBERFLAECHE)):
                get_dispatcher().dispatch(
                    Command(
                        name=name,
                        version=version,
                        body=inhalt,
                        idempotency_key=uuid.uuid4().hex,
                        tenant_ref=mandant,
                        actor_ref=f"user:{konto.pk}",
                    )
                )
        except CommandError as fehler:
            status, grund = fehler.problem.status, f"{fehler.problem.kind}: {fehler.problem.detail}"
            # So kennzeichnet der Verteiler eine unerwartete Ausnahme; eine vorgesehene Absage (503) ist kein Absturz
            if fehler.problem.kind == "interner-fehler":
                abstuerze.setdefault(f"{name} v{version}", f"{status} {fehler.__context__!r:.200}")
    texte = [q["sql"] for q in abfragen.captured_queries]
    schreibend = [s for s in texte if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
    return Ausgang(status, grund, texte, schreibend)


# =============================================================================
# Kennungen im Inhalt und ihre Modelle
# =============================================================================
def _stellen(wert: Any, pfad: Pfad = ()) -> Iterator[Pfad]:
    """Stellen im Inhalt, an denen eine Kennung steht."""
    if isinstance(wert, dict):
        for name, teil in wert.items():
            yield from _stellen(teil, (*pfad, name))
    elif isinstance(wert, list):
        for nummer, teil in enumerate(wert):
            yield from _stellen(teil, (*pfad, nummer))
    elif isinstance(wert, str) and UUID_WERT.fullmatch(wert):
        yield pfad


def _setzen(inhalt: Any, werte: Mapping[Pfad, str | list[str]]) -> Any:
    neu = copy.deepcopy(inhalt)
    for pfad, wert in werte.items():
        ziel = neu
        for schritt in pfad[:-1]:
            ziel = ziel[schritt]
        ziel[pfad[-1]] = wert
    return neu


SEITE_A, SEITE_B = Seite(mandant_a, admin_a), Seite(mandant_b, admin_b)


# =============================================================================
# Prüfung
# =============================================================================
lecks: list[str] = []
existenz: list[str] = []
bericht: list[str] = []
statistik: Counter[str] = Counter()
BESTAND_B = {bereich: bestand(PFADE[bereich], mandant_b[bereich], GEMEINSAM[bereich]) for bereich in BEREICHE}
KENNUNGEN_B = {k.lower() for teil in BESTAND_B.values() for k in teil.kennungen if "-" not in k}


def _leere_felder(schema: dict[str, Any], beispiel: Any, pfad: Pfad = ()) -> Iterator[tuple[Pfad, bool]]:
    """Felder für Kennungen, die im Beispiel fehlen oder leer sind: Stelle und ob dort eine Liste steht."""
    if isinstance(beispiel, list):
        for nummer, teil in enumerate(beispiel):
            yield from _leere_felder(schema.get("items") or {}, teil, (*pfad, nummer))
    if not isinstance(beispiel, dict):
        return
    for name, feld in schema.get("properties", {}).items():
        stelle, wert = (*pfad, name), beispiel.get(name)
        if wert not in (None, "", []):
            yield from _leere_felder(feld, wert, stelle)
        elif feld.get("format") == "uuid":
            yield stelle, False
        elif isinstance(feld.get("items"), dict) and feld["items"].get("format") == "uuid":
            yield stelle, True


def _tauschen(kopf: str, stelle: str, objekt: Model, ausgang: Ausgang, unbekannt: Ausgang) -> None:
    """B nennt an einer Stelle ein Objekt aus A; ``unbekannt`` ist die Antwort auf eine zufällige Kennung dort."""
    statistik["Tausch eines Objekts geprüft"] += 1
    if not ausgang.gelungen and (ausgang.status, ausgang.grund) != (unbekannt.status, unbekannt.grund):
        existenz.append(
            f"{kopf} bei {stelle}: {ausgang.status} {ausgang.grund[:80]} "
            f"statt {unbekannt.status} {unbekannt.grund[:80]}"
        )
    if sql := ausgang.nennt({objekt.pk.hex}):
        lecks.append(f"{kopf}: B schreibt bei {stelle} ein Objekt aus A ({type(objekt).__name__}): {sql[:200]}")


def _objekt_von_a(modell: type[Model], statt: Any = None) -> Model | None:
    if modell in GEMEINSAME_MODELLE or modell not in EIGENE_MODELLE:
        return None
    objekte = [o for o in SEITE_A.objekte(modell) if o.pk != statt]
    if not objekte:
        statistik["Tausch nicht möglich"] += 1
        return None
    return objekte[0]


def _pruefen(name: str, version: int, bereich: str, beispiel: Any, schema: dict[str, Any]) -> str:
    """Ein Beispiel eines Befehls; liefert, wie weit die Gegenprobe kam."""
    ref_a, ref_b = (f"{MANDANT_ART[bereich]}:{m[bereich].pk}" for m in (mandant_a, mandant_b))
    stellen = list(_stellen(beispiel))
    zufall = {pfad: str(uuid.uuid4()) for pfad in stellen}
    leer = _setzen(beispiel, zufall)

    # Modelle der Kennungen ablesen; ein Befehl bricht bei der ersten unbekannten ab, deshalb schrittweise
    modelle: dict[Pfad, type[Model]] = {}
    gewaehlt: dict[Pfad, Model] = {}
    ausgang = senden(name, version, leer, admin_b, ref_b)
    bester = ausgang
    for _ in range(len(stellen)):
        offen = {wert.replace("-", ""): pfad for pfad, wert in zufall.items() if pfad not in modelle}
        neu = gesuchte_modelle(ausgang.lesend, offen)
        if not neu:
            break
        modelle |= neu
        for satz in zusammengehoerig(SEITE_B, modelle):
            werte = zufall | {pfad: str(objekt.pk) for pfad, objekt in satz.items()}
            ausgang = senden(name, version, _setzen(beispiel, werte), admin_b, ref_b)
            if not gewaehlt or _rang(ausgang) >= _rang(bester):
                gewaehlt, bester = satz, ausgang
            if ausgang.gelungen:
                break
        ausgang = bester
        if bester.gelungen:
            break
    werte_b = zufall | {pfad: str(objekt.pk) for pfad, objekt in gewaehlt.items()}
    inhalt_b = _setzen(beispiel, werte_b)
    kopf = f"{name} v{version}"

    # A mit den Objekten von B, in der eigenen Organisation und in der von B
    eigen = senden(name, version, inhalt_b, admin_a, ref_a)
    gebaut = {o.pk.hex for o in gewaehlt.values() if type(o) in EIGENE_MODELLE}
    if sql := eigen.nennt(KENNUNGEN_B | gebaut):
        lecks.append(f"{kopf}: A schreibt in der eigenen Organisation ein Objekt aus B: {sql[:200]}")
    if gewaehlt and not all(type(o) in GEMEINSAME_MODELLE for o in gewaehlt.values()):
        blind = senden(name, version, leer, admin_a, ref_a)
        if (eigen.status, eigen.grund) != (blind.status, blind.grund):
            existenz.append(f"{kopf}: {eigen.status} {eigen.grund[:80]} statt {blind.status} {blind.grund[:80]}")
    fremd = senden(name, version, inhalt_b, admin_a, ref_b)
    if fremd.gelungen:
        lecks.append(f"{kopf}: gelingt A in der Organisation von B")

    # B mit einem Objekt von A an je einer Stelle
    if bester.gelungen:
        for pfad, objekt in gewaehlt.items():
            von_a = _objekt_von_a(type(objekt), objekt.pk)
            if von_a is not None:
                getauscht, unbekannt = (
                    senden(name, version, _setzen(inhalt_b, {pfad: str(wert)}), admin_b, ref_b)
                    for wert in (von_a.pk, uuid.uuid4())
                )
                _tauschen(kopf, "/".join(map(str, pfad)), von_a, getauscht, unbekannt)
        for feld, liste in _leere_felder(schema, beispiel):
            stelle = "/".join(map(str, feld))

            def mit(wert: str, feld: Pfad = feld, liste: bool = liste) -> Any:
                return _setzen(inhalt_b, {feld: [wert] if liste else wert})

            blind = uuid.uuid4()
            probe = senden(name, version, mit(str(blind)), admin_b, ref_b)
            modell = gesuchte_modelle(probe.lesend, {blind.hex: feld}).get(feld)
            von_a = _objekt_von_a(modell) if modell is not None else None
            if von_a is not None:
                _tauschen(kopf, stelle, von_a, senden(name, version, mit(str(von_a.pk)), admin_b, ref_b), probe)
            elif probe.nennt({blind.hex}):
                lecks.append(f"{kopf}: speichert bei {stelle} eine Kennung, ohne nachzusehen, ob es sie gibt")
    bericht.append(
        f"{kopf}\tB {bester.status} {bester.grund[:120]}\tA {eigen.status}\tA in B {fremd.status}\t"
        + ", ".join(f"{'/'.join(map(str, p))}={type(o).__name__}" for p, o in gewaehlt.items())
    )
    if bester.gelungen:
        return "Gegenprobe gelungen"
    return "Gegenprobe bis zum Stand des Objekts (409)" if bester.status == 409 else "ohne Gegenprobe"


def _rang(ausgang: Ausgang) -> int:
    """Wie weit ein Befehl kam: gelungen, am Stand gescheitert, am Inhalt, sonst (kein Recht, kein Objekt)."""
    return 3 if ausgang.gelungen else {409: 2, 422: 1}.get(ausgang.status, 0)


verteiler = get_dispatcher()
befehle = []
for name, version in sorted(verteiler.handlers):
    freigabe = verteiler.exposure(name, version)
    if freigabe is not None and freigabe.area in BEREICHE and name.startswith(ARGS.nur or ""):
        befehle.append((name, version, freigabe.area))
print(f"=== Prüfung: {len(befehle)} Befehle in {', '.join(BEREICHE)} ===")

RANG = ["ohne Gegenprobe", "Gegenprobe bis zum Stand des Objekts (409)", "Gegenprobe gelungen"]
for name, version, bereich in befehle:
    schema = verteiler.registry.get(name, version).schema
    beispiele = json.loads(json.dumps(schema.get("examples") or [{}]))
    ergebnisse = [_pruefen(name, version, bereich, beispiel, schema) for beispiel in beispiele[:3]]
    statistik[max(ergebnisse, key=RANG.index)] += 1

print()
for text, anzahl in sorted(statistik.items()):
    print(f"  {anzahl:4}  {text}")
fehler = [
    *lecks,
    *(f"{zeile} (verrät, dass es ein Objekt aus B gibt)" for zeile in existenz),
    *(f"{kopf}: Serverfehler {grund}" for kopf, grund in abstuerze.items()),
]
if ARGS.bericht:
    Path(ARGS.bericht).write_text("\n".join([*bericht, "", *fehler]) + "\n", "utf-8")
for zeile in fehler:
    print(f"  FAIL {zeile}")
if not befehle:
    print("  FAIL keine Befehle gefunden")
print(f"=== Ergebnis: {len(befehle)} Befehle geprüft, {len(fehler)} FAIL ===")
sys.exit(1 if fehler or not befehle else 0)
