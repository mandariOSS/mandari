# SPDX-License-Identifier: AGPL-3.0-or-later
"""
pytest-Erweiterungen für die CI (Issue #935): Migrationstests kennzeichnen, die Suite auf Teile verteilen und
belegen, dass dabei kein Test verloren geht. Eingebunden über ``pytest_plugins`` in ``mandari/conftest.py``.

Migrationstests
    Tests, die Migrationen zurück- und wieder vorspielen (``MigrationExecutor(...).migrate(...)`` oder
    ``call_command("migrate", ...)`` im Test selbst), dauern einzeln bis zu zwei Minuten. Sie bekommen das
    Kennzeichen ``migrationen`` automatisch. Die CI führt sie im Job „Migrationstests“ aus
    (``-m migrationen``), die Teile des Jobs „Test“ lassen sie aus (``-m "not migrationen"``). Spielt ein
    Test ohne Kennzeichen trotzdem Migrationen ab (etwa über eine Hilfsfunktion), scheitert er mit einem
    Hinweis; dann ``@pytest.mark.migrationen`` setzen.

Aufteilung (``--teil=N/M``)
    Führt nur Teil N von M aus. Verteilt werden ganze Testdateien nach den gemessenen Laufzeiten in
    ``mandari/testdauern.json``: die längste zuerst, jeweils auf den Teil mit der bisher kleinsten Summe.
    Dateien ohne Messwert zählen mit der mittleren Dauer je Test. Die Aufteilung hängt nur von den
    gesammelten Tests und dieser Datei ab und ist deshalb in jedem Teil und jedem xdist-Worker dieselbe.
    Innerhalb des Teils stehen die Dateien nach ihrer Dauer, die längste zuerst; mit ``--dist loadfile
    --no-loadscope-reorder`` beginnen die Worker so mit den langen Dateien (Issue #1113).
    Die Optionen dieser Erweiterung mit "=" angeben (``--teil=1/3``, ``--teil-protokoll=DIR``): Ohne Pfadangaben
    liest pytest die Befehlszeile vor dem Laden der Erweiterung und hielte den Wert sonst für einen Pfad.

Alte Migrationstests (``--migrationsauswahl=DATEI``, Issue #1113)
    Alt ist ein Migrationstest, der nur Migrationen prüft, die schon im letzten Release stecken (Stand von ``main``).
    Welche Migrationen ein Test prüft, steht in seinem Testmodul: jede Zeichenkette, die eine Migration nennt (Name
    ``0075_position_eindeutig``, Modulpfad ``apps.work.migrations.0075_…`` oder, für die Suche mit ``endswith``, die
    Endung ``_sitzungsansicht``). Alt ist der Test, wenn sein Modul mindestens eine Migration nennt und alle
    genannten im Release stecken. Die Datei schreibt ``scripts/ci_migrationsauswahl.py`` (Migrationen des Releases,
    vom Pull Request geänderte Dateien, Modus). Im Modus ``neue`` (Pull Request und Merge-Queue gegen ``dev``) lässt
    der Lauf die alten Tests aus, außer ihr Testmodul ändert sich im Pull Request; im Modus ``alle`` (Nachtlauf,
    Pull Request gegen ``main``) laufen alle. Ohne die Option laufen ebenfalls alle.

    Damit die Regel stimmt, prüft der Wächter bei jedem Migrationstest: Jede Migration, die der Test vorwärts
    einspielt (außer der Rückkehr zum neuesten Stand mit ``graph.leaf_nodes()``), ist eine der genannten oder eine
    ihrer Vorgängerinnen. Und ein Test, der Migrationen zurücknimmt, migriert danach mindestens einmal ausdrücklich
    vorwärts, nicht nur mit der Rückkehr: Sonst könnte er eine neue Migration prüfen, ohne sie zu nennen. Andernfalls
    scheitert der Test mit einem Hinweis. Einen alten Test prüft das im Nachtlauf, einen neuen schon im Pull Request.
    Der Rundlauf (``test_migrationen_rundlauf.py``) gilt nie als alt. Grenze: Migrationen in Fixtures sieht der
    Wächter nicht, nur im Test selbst.

Protokoll (``--teil-protokoll=VERZEICHNIS``)
    ``auswahl.json``: alle gesammelten Tests, die Migrationstests darunter, die Kandidaten nach ``-m``, die als alt
    ausgelassenen Migrationstests und die Tests dieses Teils (geschrieben vom ersten xdist-Worker bzw. ohne xdist vom
    Lauf selbst). ``ergebnis.json``: je Test das Ergebnis und je Datei die Laufzeit (geschrieben vom steuernden
    Prozess). ``scripts/ci_testteile.py`` prüft damit, dass über alle Teile jeder Test genau einmal lief, und
    erneuert die Laufzeiten.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import sys
import textwrap
from collections import Counter, defaultdict
from collections.abc import Callable, Generator
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import pytest

KENNZEICHEN = "migrationen"
DAUERN_DATEI = Path(__file__).resolve().parents[3] / "testdauern.json"
#: Wurzel des Repositorys: Die Pfade in der Datei von --migrationsauswahl sind relativ dazu
REPOSITORY = Path(__file__).resolve().parents[4]
AUSWAHL_DATEI = "auswahl.json"
ERGEBNIS_DATEI = "ergebnis.json"
#: Modi von --migrationsauswahl: alle Migrationstests oder nur die neuen (scripts/ci_migrationsauswahl.py)
ALLE_MIGRATIONSTESTS = "alle"
NEUE_MIGRATIONSTESTS = "neue"

_ALLE = pytest.StashKey[list[str]]()
_MIGRATIONSTESTS = pytest.StashKey[list[str]]()
_MIGRATIONSAUSWAHL = pytest.StashKey["Migrationsauswahl | None"]()

# Rangfolge, wenn ein Test mehrere Berichte hat (Aufbau, Aufruf, Abbau): das Schlechteste zählt
_RANG = {"bestanden": 0, "uebersprungen": 1, "fehlgeschlagen": 2, "fehler": 3}


# --- Migrationstests erkennen ---------------------------------------------------------------------------


@cache
def _erwaehnt_migrate(datei: str) -> bool:
    try:
        return "migrate" in Path(datei).read_text(encoding="utf-8")
    except OSError:
        return False


def _ist_migrate_aufruf(knoten: ast.AST) -> bool:
    if not isinstance(knoten, ast.Call):
        return False
    ziel = knoten.func
    if isinstance(ziel, ast.Attribute) and ziel.attr == "migrate":
        return True  # MigrationExecutor(connection).migrate([...])
    name = ziel.id if isinstance(ziel, ast.Name) else ziel.attr if isinstance(ziel, ast.Attribute) else ""
    erstes = knoten.args[0] if knoten.args else None
    return name == "call_command" and isinstance(erstes, ast.Constant) and erstes.value == "migrate"


@cache
def spielt_migrationen_ab(funktion: Callable[..., Any]) -> bool:
    """Ruft die Testfunktion selbst ``….migrate(...)`` oder ``call_command("migrate", ...)`` auf?"""
    try:
        datei = inspect.getsourcefile(funktion)
    except TypeError:
        return False
    # Vorprüfung je Datei: Quelltext nur dort zerlegen, wo "migrate" überhaupt vorkommt
    if not datei or not _erwaehnt_migrate(datei):
        return False
    try:
        baum = ast.parse(textwrap.dedent(inspect.getsource(funktion)))
    except (OSError, TypeError, SyntaxError):
        return False
    return any(_ist_migrate_aufruf(knoten) for knoten in ast.walk(baum))


# --- Alte Migrationstests (Issue #1113) -------------------------------------------------------------------

Knoten = tuple[str, str]

#: Kürzeste Endung, nach der ein Testmodul eine Migration sucht (``name.endswith("_e2e")``)
KUERZESTE_ENDUNG = 4
#: Rückweg und Wiedereinspielen aller neuen Migrationen: gilt nie als alt, sonst liefe im Pull Request mit neuer
#: Migration womöglich gar kein Migrationstest
RUNDLAUF = Path(__file__).resolve().with_name("test_migrationen_rundlauf.py")


def _relativ(datei: str | os.PathLike[str]) -> str:
    """Pfad relativ zum Repository (wie in der Datei von --migrationsauswahl), sonst absolut."""
    pfad = Path(datei).resolve()
    try:
        return pfad.relative_to(REPOSITORY).as_posix()
    except ValueError:
        return pfad.as_posix()


@cache
def _migrationen_auf_der_platte() -> tuple[dict[Knoten, str], Any]:
    """Jede Migration mit ihrer Datei (relativ zum Repository) und der Migrationsgraph, ohne Datenbank gelesen."""
    from django.db.migrations.loader import MigrationLoader

    loader = MigrationLoader(None, ignore_no_migrations=True)
    dateien: dict[Knoten, str] = {}
    for knoten, migration in loader.disk_migrations.items():
        datei = getattr(sys.modules.get(type(migration).__module__), "__file__", None)
        dateien[knoten] = _relativ(datei) if datei else ""
    return dateien, loader.graph


@cache
def _migrationen_je_name() -> dict[str, frozenset[Knoten]]:
    je_name: defaultdict[str, set[Knoten]] = defaultdict(set)
    for knoten in _migrationen_auf_der_platte()[0]:
        je_name[knoten[1]].add(knoten)
    return {name: frozenset(knoten) for name, knoten in je_name.items()}


@cache
def genannte_migrationen(datei: str) -> frozenset[Knoten]:
    """
    Migrationen, die das Testmodul ``datei`` als Zeichenkette nennt: Name (``0075_position_eindeutig``), Modulpfad
    (``apps.work.migrations.0075_position_eindeutig``) oder Endung mit führendem Unterstrich (``_sitzungsansicht``,
    für Tests, die ihre Migration mit ``endswith`` suchen). Ein Name gilt in jeder App, die ihn hat; eine Endung für
    jede Migration, die so endet. Zu viel genannt ist unschädlich, dann gilt der Test eher als neu.
    """
    try:
        baum = ast.parse(Path(datei).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return frozenset()
    alle = _migrationen_auf_der_platte()[0]
    je_name = _migrationen_je_name()
    genannt: set[Knoten] = set()
    for knoten in ast.walk(baum):
        if not (isinstance(knoten, ast.Constant) and isinstance(knoten.value, str)):
            continue
        wert = knoten.value
        for kandidat in {wert, wert.rsplit(".", 1)[-1]}:
            genannt |= je_name.get(kandidat, frozenset())
        if wert.startswith("_") and len(wert) >= KUERZESTE_ENDUNG:
            genannt |= {k for k in alle if k[1].endswith(wert)}
    return frozenset(genannt)


def vorgaengerinnen(genannt: frozenset[Knoten]) -> set[Knoten]:
    """Die genannten Migrationen samt allen, von denen sie abhängen."""
    graph = _migrationen_auf_der_platte()[1]
    return {vorher for knoten in genannt if knoten in graph.nodes for vorher in graph.forwards_plan(knoten)}


@dataclass(frozen=True)
class Migrationsschritt:
    """
    Ein Aufruf von ``executor.migrate(ziele, plan)``: ``vorwaerts`` sind die Migrationen, die er vorwärts einspielt,
    ``rueckwaerts`` sagt, ob er welche zurücknimmt. Die Rückkehr zum neuesten Stand (``graph.leaf_nodes()``, auch
    ``call_command("migrate")`` ohne Ziel) stellt nur den Ausgangsstand wieder her; ihre Migrationen stehen in
    ``rueckkehr`` statt in ``vorwaerts``.
    """

    vorwaerts: frozenset[Knoten] = frozenset()
    rueckwaerts: bool = False
    rueckkehr: frozenset[Knoten] = frozenset()


def migrationsschritt(executor: Any, ziele: list[Any] | None, plan: Any = None) -> Migrationsschritt:
    """Was ``executor.migrate(ziele, plan)`` tun wird (vor dem Aufruf berechnet, wie in Django selbst)."""
    if not ziele:
        return Migrationsschritt()
    try:
        ist_rueckkehr = set(ziele) == set(executor.loader.graph.leaf_nodes())
        schritte = plan if plan is not None else executor.migration_plan(ziele)
    except Exception:  # noqa: BLE001 - ein ungültiges Ziel meldet migrate() selbst
        return Migrationsschritt()
    vorwaerts = frozenset((migration.app_label, migration.name) for migration, zurueck in schritte if not zurueck)
    rueckwaerts = any(zurueck for _, zurueck in schritte)
    if ist_rueckkehr:
        return Migrationsschritt(rueckwaerts=rueckwaerts, rueckkehr=vorwaerts)
    return Migrationsschritt(vorwaerts=vorwaerts, rueckwaerts=rueckwaerts)


class Migrationsverlauf:
    """
    Die Migrationsschritte eines Tests (Wächter, Issue #1113). ``vorwaerts``: alles, was er ausdrücklich vorwärts
    einspielt. ``nur_rueckkehr``: Migrationen, die er nach einem Rückweg nur mit der Rückkehr zum neuesten Stand
    wieder einspielt, ohne je ausdrücklich vorwärts migriert zu haben. Dann könnte er eine neue Migration prüfen,
    ohne sie zu nennen (zurück auf die letzte des Releases, Daten anlegen, ``leaf_nodes()``, prüfen).
    """

    def __init__(self) -> None:
        self.vorwaerts: set[Knoten] = set()
        self.nur_rueckkehr: set[Knoten] = set()
        self._zurueck = False

    def aufgerufen(self, schritt: Migrationsschritt, gelungen: bool) -> None:
        """
        Ein versuchter Schritt vorwärts zählt, auch wenn er wie erwartet scheitert (eine Migration, die bei
        widersprüchlichen Daten abbricht); ein Rückweg nur, wenn er gelang (sonst etwa eine erwartete Rückweg-Sperre).
        """
        if schritt.rueckkehr and self._zurueck and not self.vorwaerts:
            self.nur_rueckkehr |= schritt.rueckkehr
        self.vorwaerts |= schritt.vorwaerts
        self._zurueck = self._zurueck or (gelungen and schritt.rueckwaerts and not schritt.rueckkehr)


def ungenannte_migrationen(datei: str, vorwaerts: set[Knoten]) -> list[Knoten]:
    """Vorwärts eingespielte Migrationen, die weder genannt noch Vorgängerin einer genannten sind."""
    if not vorwaerts:
        return []
    return sorted(vorwaerts - vorgaengerinnen(genannte_migrationen(datei)))


#: Eigene Migrationen liegen unter diesem Verzeichnis des Repositorys
EIGENE_MIGRATIONEN = "mandari/"


def ist_eigene_migration(datei: str) -> bool:
    """Eigene Migration (im Repository), nicht aus einer Abhängigkeit, auch wenn die venv unter mandari/.venv liegt."""
    return datei.startswith(EIGENE_MIGRATIONEN) and "site-packages" not in datei.split("/")


@cache
def _veroeffentlicht(release_migrationen: frozenset[str]) -> frozenset[Knoten]:
    """
    Migrationen im Release: eigene, deren Datei im Stand von main liegt, und alle aus Abhängigkeiten (Django,
    django-oauth-toolkit usw.). Diese ändert nur ein Update in ``uv.lock``; neue darunter prüft der Nachtlauf.
    """
    return frozenset(
        knoten
        for knoten, datei in _migrationen_auf_der_platte()[0].items()
        if datei in release_migrationen or not ist_eigene_migration(datei)
    )


@dataclass(frozen=True)
class Migrationsauswahl:
    """Inhalt der Datei von ``--migrationsauswahl`` (``scripts/ci_migrationsauswahl.py``)."""

    modus: str
    grund: str
    release: str
    #: Migrationsdateien im letzten Release (Stand von main), relativ zum Repository
    release_migrationen: frozenset[str]
    #: Dateien, die der Pull Request ändert, relativ zum Repository
    geaenderte_dateien: frozenset[str]

    @classmethod
    def lesen(cls, pfad: Path) -> Migrationsauswahl:
        try:
            daten = json.loads(pfad.read_text(encoding="utf-8"))
        except (OSError, ValueError) as fehler:
            raise pytest.UsageError(f"--migrationsauswahl: {pfad} nicht lesbar ({fehler})") from fehler
        modus = daten.get("modus")
        if modus not in (ALLE_MIGRATIONSTESTS, NEUE_MIGRATIONSTESTS):
            raise pytest.UsageError(f"--migrationsauswahl: unbekannter Modus {modus!r} in {pfad}")
        release_migrationen = frozenset(str(p) for p in daten.get("release_migrationen", []))
        if not release_migrationen:
            raise pytest.UsageError(f"--migrationsauswahl: keine Migrationen des Releases in {pfad}")
        return cls(
            modus=modus,
            grund=str(daten.get("grund", "")),
            release=str(daten.get("release", "")),
            release_migrationen=release_migrationen,
            geaenderte_dateien=frozenset(str(p) for p in daten.get("geaenderte_dateien", [])),
        )

    def veroeffentlicht(self) -> frozenset[Knoten]:
        """Migrationen (App, Name), deren Datei im Release steckt."""
        return _veroeffentlicht(self.release_migrationen)

    def ist_alt(self, datei: str | os.PathLike[str]) -> bool:
        """Prüft das Testmodul nur Migrationen des Releases und ändert der Pull Request es nicht?"""
        if _relativ(datei) in self.geaenderte_dateien or Path(datei).resolve() == RUNDLAUF:
            return False
        genannt = genannte_migrationen(str(Path(datei).resolve()))
        return bool(genannt) and genannt <= self.veroeffentlicht()


def migrationsauswahl(config: pytest.Config) -> Migrationsauswahl | None:
    """Die Auswahl dieses Laufs (``--migrationsauswahl``), ohne die Option ``None``."""
    return config.stash.get(_MIGRATIONSAUSWAHL, None)


def releasestand(graph: Any, veroeffentlicht: frozenset[Knoten]) -> list[tuple[str, str | None]]:
    """
    Ziele für ``MigrationExecutor.migrate``, die jede App mit neuen Migrationen auf den Stand des Releases
    zurücknehmen: ihre letzte veröffentlichte Migration, oder ``None`` für eine App, die es im Release nicht gab.
    """
    apps = sorted({app for app, name in graph.nodes if (app, name) not in veroeffentlicht})
    ziele: list[tuple[str, str | None]] = []
    for app in apps:
        alt = {k for k in graph.nodes if k[0] == app and k in veroeffentlicht}
        letzte = sorted(k for k in alt if not any(kind.key in alt for kind in graph.node_map[k].children))
        if len(letzte) > 1:
            raise ValueError(f"{app}: mehrere letzte Migrationen im Release {letzte}")
        ziele.append(letzte[0] if letzte else (app, None))
    return ziele


# --- Aufteilung -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Teil:
    nummer: int
    anzahl: int

    @classmethod
    def lesen(cls, wert: str) -> Teil:
        nummer, trenner, anzahl = wert.partition("/")
        try:
            teil = cls(int(nummer), int(anzahl))
        except ValueError:
            teil = cls(0, 0)
        if not trenner or not 1 <= teil.nummer <= teil.anzahl:
            raise pytest.UsageError(f"--teil erwartet N/M mit 1 <= N <= M, nicht {wert!r}")
        return teil


def datei_der_kennung(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


#: Angenommene Dauer eines Migrationstests ohne Messwert (Sekunden); gemessen 2 bis fast 300
JE_MIGRATIONSTEST = 60.0


def dauern_lesen(pfad: Path, migrationen: bool = False) -> tuple[dict[str, float], float]:
    """Gemessene Sekunden je Testdatei und die mittlere Dauer je Test (für Dateien ohne Messwert).

    ``migrationen``: die Laufzeiten des Jobs Migrationstests (Abschnitt ``migrationen``, Issue #1113) statt der Teile
    des Jobs „Test“.
    """
    if not pfad.is_file():
        return {}, JE_MIGRATIONSTEST if migrationen else 1.0
    daten = json.loads(pfad.read_text(encoding="utf-8"))
    if migrationen:
        dauern = {str(datei): float(sekunden) for datei, sekunden in daten.get("migrationen", {}).items()}
        return dauern, float(daten.get("je_migrationstest", JE_MIGRATIONSTEST))
    dauern = {str(datei): float(sekunden) for datei, sekunden in daten.get("dateien", {}).items()}
    return dauern, float(daten.get("je_test", 1.0))


def gewichte(tests_je_datei: dict[str, int], dauern: dict[str, float], je_test: float) -> dict[str, float]:
    """Erwartete Sekunden je Datei: der Messwert, sonst die Zahl der Tests mal die mittlere Dauer je Test."""
    return {datei: dauern.get(datei, tests * je_test) for datei, tests in tests_je_datei.items()}


def aufteilen(tests_je_datei: dict[str, int], dauern: dict[str, float], je_test: float, anzahl: int) -> list[list[str]]:
    """Ganze Dateien auf ``anzahl`` Teile verteilen, längste zuerst auf den Teil mit der kleinsten Summe.

    Jeder Teil nennt seine Dateien in dieser Reihenfolge, die längste zuerst.
    """
    gewicht = gewichte(tests_je_datei, dauern, je_test)
    lasten = [0.0] * anzahl
    teile: list[list[str]] = [[] for _ in range(anzahl)]
    for datei in sorted(gewicht, key=lambda d: (-gewicht[d], d)):
        ziel = min(range(anzahl), key=lambda i: (lasten[i], i))
        teile[ziel].append(datei)
        lasten[ziel] += gewicht[datei]
    return teile


def laengste_zuerst(items: list[pytest.Item], reihenfolge: list[str]) -> list[pytest.Item]:
    """Tests nach ``reihenfolge`` der Dateien ordnen; innerhalb einer Datei bleibt die gesammelte Reihenfolge.

    pytest-xdist verteilt mit ``--dist loadfile --no-loadscope-reorder`` die Dateien in dieser Reihenfolge an
    die Worker. Die längste zuerst: Sonst begann eine Datei von sechs Minuten erst gegen Ende, und ein Worker
    lief noch Minuten allein weiter, während die anderen schon fertig waren (Issue #1113).
    """
    rang = {datei: i for i, datei in enumerate(reihenfolge)}
    return sorted(items, key=lambda item: rang.get(datei_der_kennung(item.nodeid), len(rang)))


def _json_schreiben(pfad: Path, daten: dict[str, Any]) -> None:
    pfad.parent.mkdir(parents=True, exist_ok=True)
    zwischen = pfad.with_name(f".{pfad.name}.{os.getpid()}")
    zwischen.write_text(json.dumps(daten, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    zwischen.replace(pfad)


class _Aufteilung:
    """
    Läuft nach der Auswahl mit ``-m`` (trylast), lässt im Modus ``neue`` die alten Migrationstests aus und behält nur
    die Dateien des eigenen Teils.
    """

    def __init__(
        self, teil: Teil | None, dauern: Path, protokoll: Path | None, auswahl: Migrationsauswahl | None = None
    ) -> None:
        self.teil = teil
        self.dauern = dauern
        self.protokoll = protokoll
        self.auswahl = auswahl

    def _alte_auslassen(self, config: pytest.Config, items: list[pytest.Item]) -> list[str]:
        """Modus ``neue``: alte Migrationstests abwählen (Issue #1113); ihre Kennungen fürs Protokoll."""
        if self.auswahl is None or self.auswahl.modus != NEUE_MIGRATIONSTESTS:
            return []
        alt = [item for item in items if item.get_closest_marker(KENNZEICHEN) and self.auswahl.ist_alt(item.path)]
        if alt:
            config.hook.pytest_deselected(items=alt)
            weg = {id(item) for item in alt}
            items[:] = [item for item in items if id(item) not in weg]
        return sorted(item.nodeid for item in alt)

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config: pytest.Config, items: list[pytest.Item]) -> None:
        if self.teil is None and self.protokoll is None and self.auswahl is None:
            return
        kandidaten = sorted(item.nodeid for item in items)
        alt = self._alte_auslassen(config, items)
        if self.teil is not None:
            migrationen = (config.option.markexpr or "").strip() == KENNZEICHEN
            dauern, je_test = dauern_lesen(self.dauern, migrationen=migrationen)
            tests_je_datei = Counter(datei_der_kennung(item.nodeid) for item in items)
            reihenfolge = aufteilen(dict(tests_je_datei), dauern, je_test, self.teil.anzahl)[self.teil.nummer - 1]
            eigene = set(reihenfolge)
            weg = [item for item in items if datei_der_kennung(item.nodeid) not in eigene]
            if weg:
                config.hook.pytest_deselected(items=weg)
            items[:] = [item for item in items if datei_der_kennung(item.nodeid) in eigene]
            # Längste Dateien zuerst nur für "Test" (--dist loadfile). Die Migrationstests verteilt worksteal anfangs in
            # zusammenhängenden Blöcken: Vorn sortiert, bekäme ein Worker die beiden längsten Tests nacheinander.
            if not migrationen:
                # sorted() ist stabil: Tests einer Datei behalten ihre Reihenfolge
                items[:] = laengste_zuerst(items, reihenfolge)
        worker = getattr(config, "workerinput", {}).get("workerid")
        if self.protokoll is not None and worker in (None, "gw0"):
            _json_schreiben(
                self.protokoll / AUSWAHL_DATEI,
                {
                    "auswahl": config.option.markexpr or "",
                    "teil": self.teil.nummer if self.teil else 1,
                    "teile": self.teil.anzahl if self.teil else 1,
                    "alle": config.stash.get(_ALLE, kandidaten),
                    "migrationstests": config.stash.get(_MIGRATIONSTESTS, []),
                    "kandidaten": kandidaten,
                    # Issue #1113: Modus der Migrationstests und die als alt ausgelassenen (nur im Modus "neue")
                    "migrationstests_modus": self.auswahl.modus if self.auswahl else ALLE_MIGRATIONSTESTS,
                    "migrationsauswahl": (
                        {"grund": self.auswahl.grund, "release": self.auswahl.release} if self.auswahl else {}
                    ),
                    "alt_ausgelassen": alt,
                    "ausgewaehlt": sorted(item.nodeid for item in items),
                },
            )


class _Ergebnisprotokoll:
    """Im steuernden Prozess: Ergebnis je Test und Laufzeit je Datei (unter xdist aus den Berichten der Worker)."""

    def __init__(self, protokoll: Path) -> None:
        self.protokoll = protokoll
        self.ergebnisse: dict[str, str] = {}
        self.dauern: defaultdict[str, float] = defaultdict(float)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.dauern[datei_der_kennung(report.nodeid)] += report.duration
        if report.failed:
            status = "fehlgeschlagen" if report.when == "call" else "fehler"
        elif report.skipped:
            status = "uebersprungen"
        elif report.when == "call":
            status = "bestanden"
        else:
            return
        bisher = self.ergebnisse.get(report.nodeid)
        if bisher is None or _RANG[status] > _RANG[bisher]:
            self.ergebnisse[report.nodeid] = status

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self) -> None:
        _json_schreiben(
            self.protokoll / ERGEBNIS_DATEI,
            {"ergebnisse": self.ergebnisse, "dauern": {d: round(s, 3) for d, s in self.dauern.items()}},
        )


# --- Hooks ------------------------------------------------------------------------------------------------


def pytest_addoption(parser: pytest.Parser) -> None:
    gruppe = parser.getgroup("mandari", "Aufteilung der Testsuite (CI, Issue #935)")
    gruppe.addoption("--teil", default=None, metavar="N/M", help="nur Teil N von M ausführen (ganze Dateien)")
    gruppe.addoption(
        "--testdauern",
        default=str(DAUERN_DATEI),
        metavar="DATEI",
        help="gemessene Sekunden je Testdatei für --teil (Standard: mandari/testdauern.json)",
    )
    gruppe.addoption(
        "--teil-protokoll",
        default=None,
        metavar="VERZEICHNIS",
        help="Auswahl und Ergebnis je Test als JSON ablegen (Prüfung mit scripts/ci_testteile.py)",
    )
    gruppe.addoption(
        "--migrationsauswahl",
        default=None,
        metavar="DATEI",
        help="Migrationen des letzten Releases und Modus (scripts/ci_migrationsauswahl.py): im Modus 'neue' "
        "die alten Migrationstests auslassen (Issue #1113)",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{KENNZEICHEN}: spielt Migrationen zurück und wieder vor; wird automatisch gesetzt, eigener CI-Job",
    )
    wert = config.getoption("teil")
    teil = Teil.lesen(wert) if wert else None
    protokoll_wert = config.getoption("teil_protokoll")
    protokoll = Path(protokoll_wert).resolve() if protokoll_wert else None
    auswahl_wert = config.getoption("migrationsauswahl")
    auswahl = Migrationsauswahl.lesen(Path(auswahl_wert)) if auswahl_wert else None
    config.stash[_MIGRATIONSAUSWAHL] = auswahl
    config.pluginmanager.register(
        _Aufteilung(teil, Path(config.getoption("testdauern")), protokoll, auswahl), "mandari-teil"
    )
    if protokoll is not None and not hasattr(config, "workerinput"):
        config.pluginmanager.register(_Ergebnisprotokoll(protokoll), "mandari-teil-protokoll")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Kennzeichen setzen, bevor ``-m`` auswählt; dazu die vollständige Liste für das Protokoll merken."""
    for item in items:
        if (
            isinstance(item, pytest.Function)
            and item.get_closest_marker(KENNZEICHEN) is None
            and spielt_migrationen_ab(item.function)
        ):
            item.add_marker(KENNZEICHEN)
    config.stash[_ALLE] = sorted(item.nodeid for item in items)
    config.stash[_MIGRATIONSTESTS] = sorted(item.nodeid for item in items if item.get_closest_marker(KENNZEICHEN))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    """
    Wächter: Ein Test ohne Kennzeichen darf keine Migrationen abspielen (sonst liefe er im falschen Job). Ein
    Migrationstest muss jede Migration, die er vorwärts einspielt, in seinem Modul nennen (oder eine ihrer
    Nachfolgerinnen), und nach einem Rückweg mindestens einmal ausdrücklich vorwärts migrieren, nicht nur mit der
    Rückkehr zum neuesten Stand: Daran erkennt die CI, ob er nur Migrationen des letzten Releases prüft (Issue #1113).
    """
    from django.db.migrations.executor import MigrationExecutor

    gekennzeichnet = item.get_closest_marker(KENNZEICHEN) is not None
    original = MigrationExecutor.migrate
    aufrufe: list[object] = []
    verlauf = Migrationsverlauf()

    def beobachtet(self: MigrationExecutor, *args: Any, **kwargs: Any) -> Any:
        aufrufe.append(args)
        if not gekennzeichnet:
            return original(self, *args, **kwargs)
        # Ziele einmal in eine Liste: ein Generator wäre nach dem Berechnen des Schritts sonst leer
        if "targets" in kwargs:
            kwargs["targets"] = ziele = None if kwargs["targets"] is None else list(kwargs["targets"])
        elif args:
            ziele = None if args[0] is None else list(args[0])
            args = (ziele, *args[1:])
        else:
            ziele = None
        plan = kwargs["plan"] if "plan" in kwargs else (args[1] if len(args) > 1 else None)
        schritt = migrationsschritt(self, ziele, plan)
        gelungen = False
        try:
            ergebnis = original(self, *args, **kwargs)
            gelungen = True
            return ergebnis
        finally:
            verlauf.aufgerufen(schritt, gelungen)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(MigrationExecutor, "migrate", beobachtet)
        ergebnis = yield
    if not gekennzeichnet and aufrufe:
        pytest.fail(
            f"{item.nodeid} spielt Migrationen ab, ist aber nicht als Migrationstest gekennzeichnet. "
            "Bitte @pytest.mark.migrationen setzen (eigener CI-Job, siehe apps/common/tests/testlauf.py).",
            pytrace=False,
        )
    if verlauf.nur_rueckkehr and Path(item.path).resolve() != RUNDLAUF:
        namen = ", ".join(f"{app}.{name}" for app, name in sorted(verlauf.nur_rueckkehr)[:3])
        pytest.fail(
            f"{item.nodeid} nimmt Migrationen zurück und spielt sie nur mit der Rückkehr zum neuesten Stand "
            f"(graph.leaf_nodes() bzw. migrate ohne Ziel) wieder ein, darunter {namen}. Bitte vorher ausdrücklich auf "
            'die geprüfte Migration vorwärts migrieren und sie im Modul nennen (NACHHER = ("work", "0100_…")): Sonst '
            "erkennt die CI nicht, dass der Test eine neue Migration prüft (Issue #1113, apps/common/tests/testlauf.py).",
            pytrace=False,
        )
    vorwaerts = verlauf.vorwaerts
    ungenannt = ungenannte_migrationen(str(item.path), vorwaerts) if vorwaerts else []
    if ungenannt:
        namen = ", ".join(f"{app}.{name}" for app, name in ungenannt)
        pytest.fail(
            f"{item.nodeid} spielt {namen} vorwärts ein, das Testmodul nennt sie aber nicht. Bitte den Namen der "
            'Migration als Zeichenkette ins Modul schreiben, etwa VORHER/NACHHER = ("work", "0075_…") oder '
            '@pytest.mark.migrationen("0075_…"); bei einer Suche mit endswith die Endung "_…". Daran erkennt die CI, '
            "ob der Test nur Migrationen des letzten Releases prüft (Issue #1113, apps/common/tests/testlauf.py).",
            pytrace=False,
        )
    return ergebnis
