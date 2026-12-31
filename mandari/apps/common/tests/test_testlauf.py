# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Aufteilung der Testsuite für die CI (Issue #935): ``apps/common/tests/testlauf.py`` und ``scripts/ci_testteile.py``.

Die Aufteilung muss vollständig, überschneidungsfrei und in jedem Prozess gleich sein, sonst gingen Tests zwischen
den Teilen verloren. Migrationstests werden am Aufruf von ``….migrate(...)`` erkannt; ein Test ohne Kennzeichen,
der trotzdem migriert, scheitert am Wächter.
"""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Generator
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.common.tests import testlauf

SKRIPT = Path(__file__).resolve().parents[4] / "scripts" / "ci_testteile.py"


# --- Migrationstests erkennen -----------------------------------------------------------------------------


def _beispiel_executor() -> None:
    executor = MigrationExecutor(connection)
    executor.migrate([("events", None)])


def _beispiel_call_command() -> None:
    call_command("migrate", "events", "zero")


def _beispiel_nur_historischer_stand() -> None:
    # Nur den alten Stand lesen ist kein Migrationstest
    MigrationExecutor(connection).loader.project_state([("events", "0001_initial")])
    call_command("check")


def test_migrationstests_werden_am_aufruf_erkannt() -> None:
    assert testlauf.spielt_migrationen_ab(_beispiel_executor)
    assert testlauf.spielt_migrationen_ab(_beispiel_call_command)
    assert not testlauf.spielt_migrationen_ab(_beispiel_nur_historischer_stand)
    assert not testlauf.spielt_migrationen_ab(len)  # ohne Quelltext


def test_bekannter_migrationstest_wird_erkannt() -> None:
    from apps.events.tests import test_journal

    assert testlauf.spielt_migrationen_ab(test_journal.test_migration_laesst_sich_zurueck_und_wieder_einspielen)
    assert not testlauf.spielt_migrationen_ab(test_journal.test_lease_ist_eindeutig_je_rolle)


class _Element:
    def __init__(self, gekennzeichnet: bool) -> None:
        self.nodeid = "apps/x/tests/test_y.py::test_z"
        self.gekennzeichnet = gekennzeichnet

    def get_closest_marker(self, name: str) -> object | None:
        return object() if self.gekennzeichnet and name == testlauf.KENNZEICHEN else None


def _waechter(element: _Element) -> Generator[None, object, object]:
    return testlauf.pytest_runtest_call(cast(pytest.Item, element))


# Ersatz für MigrationExecutor.migrate im Aufrufteil des Tests (nicht über die Fixture monkeypatch: deren Abbau
# käme erst nach dem Wächter dieses Tests selbst und hinterließe dessen Hülle). Aufgerufen wird über eine Variable,
# sonst hielte die Erkennung diese Tests selbst für Migrationstests.


def test_waechter_laesst_ungekennzeichnete_migration_scheitern() -> None:
    aufrufe: list[object] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(MigrationExecutor, "migrate", lambda self, *args, **kwargs: aufrufe.append(args))
        lauf = _waechter(_Element(gekennzeichnet=False))
        next(lauf)
        migrieren = MigrationExecutor.migrate
        migrieren(cast(MigrationExecutor, None), [("events", None)])
        with pytest.raises(pytest.fail.Exception, match="nicht als Migrationstest gekennzeichnet"):
            lauf.send(None)
    assert aufrufe == [([("events", None)],)], "der Aufruf selbst geht durch"


def test_waechter_laesst_gekennzeichnete_und_migrationsfreie_tests_durch() -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(MigrationExecutor, "migrate", lambda self, *args, **kwargs: None)
        lauf = _waechter(_Element(gekennzeichnet=True))
        next(lauf)
        migrieren = MigrationExecutor.migrate
        migrieren(cast(MigrationExecutor, None), [])
        with pytest.raises(StopIteration):
            lauf.send(None)

        lauf = _waechter(_Element(gekennzeichnet=False))
        next(lauf)
        with pytest.raises(StopIteration):
            lauf.send(None)


# --- Alte Migrationstests (Issue #1113) -------------------------------------------------------------------

POSITION = ("work", "0075_position_eindeutig")
DANACH = ("work", "0076_kommentar_vorschlag")


def _testmodul(tmp_path: Path, name: str, inhalt: str) -> Path:
    datei = tmp_path / name
    datei.write_text(inhalt, encoding="utf-8")
    return datei


def _eigene_migrationsdateien() -> frozenset[str]:
    dateien = testlauf._migrationen_auf_der_platte()[0]
    return frozenset(d for d in dateien.values() if testlauf.ist_eigene_migration(d))


def _auswahl(
    modus: str = testlauf.NEUE_MIGRATIONSTESTS, ohne: tuple[str, ...] = (), geaendert: tuple[str, ...] = ()
) -> testlauf.Migrationsauswahl:
    release = frozenset(d for d in _eigene_migrationsdateien() if not any(d.endswith(f"/{n}.py") for n in ohne))
    return testlauf.Migrationsauswahl(modus, "Test", "abc", release, frozenset(geaendert))


def test_genannte_migrationen_aus_name_modulpfad_und_endung(tmp_path: Path) -> None:
    modul = _testmodul(
        tmp_path,
        "test_genannt.py",
        'VORHER = ("work", "0074_sitzungsreihe_automatik")\n'
        'MIGRATION = "apps.work.migrations.0075_position_eindeutig"\n'
        'ENDUNG = "_kommentar_vorschlag"\n',
    )
    genannt = testlauf.genannte_migrationen(str(modul))
    assert {("work", "0074_sitzungsreihe_automatik"), POSITION, DANACH} <= genannt
    # Eine zu kurze Endung zählt nicht (sonst träfe "_id" beliebige Migrationen); ein Name gilt in jeder App
    assert testlauf.genannte_migrationen(str(_testmodul(tmp_path, "test_kurz.py", 'X = "_on"\n'))) == frozenset()
    erste = testlauf.genannte_migrationen(str(_testmodul(tmp_path, "test_erste.py", 'X = "0001_initial"\n')))
    assert {("events", "0001_initial"), ("auth", "0001_initial")} <= erste
    assert testlauf.genannte_migrationen(str(_testmodul(tmp_path, "test_ohne.py", 'X = "nichts"\n'))) == frozenset()


def test_alt_nur_wenn_alle_genannten_migrationen_im_release_stecken(tmp_path: Path) -> None:
    modul = _testmodul(tmp_path, "test_alt.py", 'NACHHER = ("work", "0075_position_eindeutig")\n')
    ohne_name = _testmodul(tmp_path, "test_rundlauf.py", 'GRUND = "nennt keine Migration"\n')

    assert _auswahl().ist_alt(modul)
    assert not _auswahl(ohne=("0075_position_eindeutig",)).ist_alt(modul), "Migration nach dem Release"
    assert not _auswahl(geaendert=(testlauf._relativ(modul),)).ist_alt(modul), "Testmodul im Pull Request geändert"
    assert not _auswahl().ist_alt(ohne_name), "nennt keine Migration: gilt nie als alt"


def test_rundlauf_gilt_nie_als_alt() -> None:
    """Sonst liefe im Pull Request mit neuer Migration womöglich gar kein Migrationstest (Prüfung zu #1113)."""
    assert testlauf.RUNDLAUF.is_file()
    assert not _auswahl().ist_alt(testlauf.RUNDLAUF)


def test_migrationen_aus_abhaengigkeiten_gelten_als_veroeffentlicht() -> None:
    """Django und Co. liegen nicht im Repository; neue darunter kommen nur mit uv.lock (Nachtlauf)."""
    auswahl = testlauf.Migrationsauswahl("neue", "", "", frozenset({"mandari/x.py"}), frozenset())
    assert ("auth", "0001_initial") in auswahl.veroeffentlicht()
    assert POSITION not in auswahl.veroeffentlicht()
    assert POSITION in _auswahl().veroeffentlicht()


def test_venv_im_repository_zaehlt_nicht_als_eigene_migration() -> None:
    """uv legt die venv lokal unter mandari/.venv an: Django-Migrationen gälten sonst als unveröffentlicht."""
    assert testlauf.ist_eigene_migration("mandari/apps/work/migrations/0075_position_eindeutig.py")
    venv = "mandari/.venv/Lib/site-packages/django/contrib/auth/migrations/0001_initial.py"
    assert not testlauf.ist_eigene_migration(venv)
    assert not testlauf.ist_eigene_migration("/usr/lib/python3/site-packages/x/migrations/0001_initial.py")


def test_migrationsauswahl_wird_streng_gelesen(tmp_path: Path) -> None:
    datei = tmp_path / "auswahl.json"
    daten = {"modus": "neue", "grund": "g", "release": "abc", "release_migrationen": ["mandari/a.py"]}
    datei.write_text(json.dumps({**daten, "geaenderte_dateien": ["mandari/b.py"]}), encoding="utf-8")
    auswahl = testlauf.Migrationsauswahl.lesen(datei)
    assert (auswahl.modus, auswahl.geaenderte_dateien) == ("neue", frozenset({"mandari/b.py"}))
    for falsch in ({**daten, "modus": "einige"}, {**daten, "release_migrationen": []}):
        datei.write_text(json.dumps(falsch), encoding="utf-8")
        with pytest.raises(pytest.UsageError):
            testlauf.Migrationsauswahl.lesen(datei)
    with pytest.raises(pytest.UsageError):
        testlauf.Migrationsauswahl.lesen(tmp_path / "fehlt.json")


def test_releasestand_nimmt_jede_app_mit_neuen_migrationen_zurueck() -> None:
    from django.db.migrations.graph import MigrationGraph

    graph = MigrationGraph()
    for knoten in [("a", "0001"), ("a", "0002"), ("a", "0003"), ("b", "0001"), ("c", "0001")]:
        graph.add_node(knoten, None)
    graph.add_dependency(None, ("a", "0002"), ("a", "0001"))
    graph.add_dependency(None, ("a", "0003"), ("a", "0002"))
    graph.add_dependency(None, ("b", "0001"), ("a", "0003"))
    veroeffentlicht = frozenset({("a", "0001"), ("a", "0002"), ("c", "0001")})
    # a auf seine letzte Migration im Release, b gab es im Release nicht, c ist unverändert
    assert testlauf.releasestand(graph, veroeffentlicht) == [("a", "0002"), ("b", None)]
    alles = frozenset(graph.nodes)
    assert testlauf.releasestand(graph, alles) == []
    graph.add_node(("a", "0002b"), None)
    graph.add_dependency(None, ("a", "0002b"), ("a", "0001"))
    with pytest.raises(ValueError, match="mehrere letzte Migrationen"):
        testlauf.releasestand(graph, veroeffentlicht | {("a", "0002b")})


class _Migration:
    def __init__(self, knoten: tuple[str, str]) -> None:
        self.app_label, self.name = knoten


def _executor(neuester: list[tuple[str, str]], plan: list[tuple[tuple[str, str], bool]]) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        loader=SimpleNamespace(graph=SimpleNamespace(leaf_nodes=lambda: neuester)),
        migration_plan=lambda ziele: [(_Migration(knoten), rueckwaerts) for knoten, rueckwaerts in plan],
    )


def test_migrationsschritt_trennt_vorwaerts_rueckwaerts_und_rueckkehr() -> None:
    schritt = testlauf.Migrationsschritt
    zurueck = _executor([DANACH], [(DANACH, True)])
    vor = _executor([DANACH], [(DANACH, False)])
    assert testlauf.migrationsschritt(zurueck, [POSITION]) == schritt(rueckwaerts=True)
    assert testlauf.migrationsschritt(vor, [POSITION]) == schritt(vorwaerts=frozenset({DANACH}))
    assert testlauf.migrationsschritt(vor, [DANACH]) == schritt(rueckkehr=frozenset({DANACH})), "neuester Stand"
    assert testlauf.migrationsschritt(vor, []) == testlauf.migrationsschritt(vor, None) == schritt()
    eigener_plan = [(_Migration(POSITION), False)]
    assert testlauf.migrationsschritt(zurueck, [POSITION], eigener_plan) == schritt(vorwaerts=frozenset({POSITION}))


def test_verlauf_meldet_rueckweg_ohne_ausdrueckliches_vorwaerts() -> None:
    """Prüfung zu #1113: zurück auf die letzte Migration des Releases, Daten anlegen, leaf_nodes(), prüfen."""
    zurueck = testlauf.Migrationsschritt(rueckwaerts=True)
    vor = testlauf.Migrationsschritt(vorwaerts=frozenset({POSITION}))
    rueckkehr = testlauf.Migrationsschritt(rueckkehr=frozenset({DANACH}))
    gescheitert = False
    for schritte, gemeldet in (
        (((zurueck, True), (rueckkehr, True)), {DANACH}),
        # Üblich: VORHER (zurück), NACHHER (vor), wieder VORHER (Rückweg prüfen), Rückkehr
        (((zurueck, True), (vor, True), (zurueck, True), (rueckkehr, True)), set()),
        (((rueckkehr, True),), set()),
        # Vorwärts versucht, bricht wie erwartet ab (test_position_eindeutig: Widerspruch in den Daten)
        (((zurueck, True), (vor, gescheitert), (rueckkehr, True)), set()),
        # Rückweg wie erwartet gesperrt: nichts zurückgenommen
        (((zurueck, gescheitert), (rueckkehr, True)), set()),
    ):
        verlauf = testlauf.Migrationsverlauf()
        for schritt, gelungen in schritte:
            verlauf.aufgerufen(schritt, gelungen)
        assert verlauf.nur_rueckkehr == gemeldet


def test_ungenannte_migrationen_ausser_den_genannten_und_ihren_vorgaengerinnen(tmp_path: Path) -> None:
    modul = str(_testmodul(tmp_path, "test_n.py", 'NACHHER = ("work", "0075_position_eindeutig")\n'))
    assert testlauf.ungenannte_migrationen(modul, {POSITION, ("work", "0074_sitzungsreihe_automatik")}) == []
    assert testlauf.ungenannte_migrationen(modul, {POSITION, DANACH}) == [DANACH]
    assert testlauf.ungenannte_migrationen(modul, set()) == []


class _Migrationstest(_Element):
    def __init__(self, pfad: Path) -> None:
        super().__init__(gekennzeichnet=True)
        self.path = pfad


def test_waechter_verlangt_die_eingespielten_migrationen_im_testmodul(tmp_path: Path) -> None:
    """Issue #1113: Ohne den Namen im Modul ließe sich nicht erkennen, ob der Test eine Migration des Releases prüft."""
    executor = _executor([("work", "9999_neuester_stand")], [])
    for name, nennt, scheitert in (("test_ohne.py", "", True), ("test_mit.py", "0076_kommentar_vorschlag", False)):
        element = _Migrationstest(_testmodul(tmp_path, name, f'X = "{nennt}"\n'))
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(MigrationExecutor, "migrate", lambda self, *args, **kwargs: None)
            lauf = _waechter(element)
            next(lauf)
            migrieren = MigrationExecutor.migrate
            migrieren(cast(MigrationExecutor, executor), [DANACH], cast(Any, [(_Migration(DANACH), False)]))
            if scheitert:
                with pytest.raises(pytest.fail.Exception, match="work.0076_kommentar_vorschlag vorwärts ein"):
                    lauf.send(None)
            else:
                with pytest.raises(StopIteration):
                    lauf.send(None)


def test_waechter_verlangt_nach_dem_rueckweg_ein_ausdrueckliches_vorwaerts(tmp_path: Path) -> None:
    """Prüfung zu #1113: Wer nur mit leaf_nodes() wieder vorgeht, könnte eine neue Migration ungenannt prüfen."""
    neuester = ("work", "9999_neuester_stand")
    executor = cast(MigrationExecutor, _executor([neuester], []))
    modul = _testmodul(tmp_path, "test_zurueck.py", 'VORHER = ("work", "0075_position_eindeutig")\n')
    for pfad, scheitert in ((modul, True), (testlauf.RUNDLAUF, False)):
        erhalten: list[Any] = []
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(MigrationExecutor, "migrate", lambda self, ziele, plan=None, e=erhalten: e.append(ziele))
            lauf = _waechter(_Migrationstest(pfad))
            next(lauf)
            migrieren = MigrationExecutor.migrate
            migrieren(executor, cast(Any, iter([POSITION])), cast(Any, [(_Migration(DANACH), True)]))
            migrieren(executor, [neuester], cast(Any, [(_Migration(DANACH), False)]))
            assert erhalten == [[POSITION], [neuester]], "Ziele als Liste weitergereicht, auch aus einem Iterator"
            if scheitert:
                with pytest.raises(pytest.fail.Exception, match="nur mit der Rückkehr zum neuesten Stand"):
                    lauf.send(None)
            else:
                with pytest.raises(StopIteration):
                    lauf.send(None)


class _Konfiguration:
    def __init__(self) -> None:
        self.abgewaehlt: list[Any] = []
        self.hook = self
        self.stash: dict[Any, Any] = {}

    def pytest_deselected(self, items: list[Any]) -> None:
        self.abgewaehlt.extend(items)


class _Gesammelt:
    def __init__(self, nodeid: str, pfad: Path, gekennzeichnet: bool) -> None:
        self.nodeid = nodeid
        self.path = pfad
        self.gekennzeichnet = gekennzeichnet

    def get_closest_marker(self, name: str) -> object | None:
        return object() if self.gekennzeichnet and name == testlauf.KENNZEICHEN else None


def test_modus_neue_laesst_nur_die_alten_migrationstests_aus(tmp_path: Path) -> None:
    alt = _testmodul(tmp_path, "test_alt.py", 'X = "0075_position_eindeutig"\n')
    neu = _testmodul(tmp_path, "test_neu.py", 'X = "keine"\n')
    gesammelt = [
        _Gesammelt("test_alt.py::test_m", alt, True),
        _Gesammelt("test_alt.py::test_normal", alt, False),
        _Gesammelt("test_neu.py::test_m", neu, True),
    ]
    for modus, ausgelassen in (("neue", ["test_alt.py::test_m"]), ("alle", [])):
        aufteilung = testlauf._Aufteilung(None, Path("fehlt.json"), None, _auswahl(modus))
        konfiguration = _Konfiguration()
        items = list(gesammelt)
        assert aufteilung._alte_auslassen(cast(pytest.Config, konfiguration), cast(Any, items)) == ausgelassen
        assert [i.nodeid for i in konfiguration.abgewaehlt] == ausgelassen
        assert [i.nodeid for i in items] == [g.nodeid for g in gesammelt if g.nodeid not in ausgelassen]


# --- Aufteilung -------------------------------------------------------------------------------------------


def test_teil_wird_streng_gelesen() -> None:
    assert testlauf.Teil.lesen("2/3") == testlauf.Teil(2, 3)
    for falsch in ("0/3", "4/3", "3", "a/b", "1/0", ""):
        with pytest.raises(pytest.UsageError):
            testlauf.Teil.lesen(falsch)


def test_aufteilung_ist_vollstaendig_ueberschneidungsfrei_und_ausgeglichen() -> None:
    dateien = {f"apps/a/tests/test_{i:03}.py": 1 + i % 7 for i in range(200)}
    dauern = {datei: float(1 + (i * 37) % 90) for i, datei in enumerate(dateien) if i % 5}
    teile = testlauf.aufteilen(dateien, dauern, 0.5, 3)

    alle = [datei for teil in teile for datei in teil]
    assert sorted(alle) == sorted(dateien) and len(alle) == len(set(alle))
    lasten = [sum(dauern.get(d, dateien[d] * 0.5) for d in teil) for teil in teile]
    assert max(lasten) - min(lasten) <= max(dauern.values())
    # Gleiche Eingabe, gleiche Aufteilung – unabhängig von der Reihenfolge der Sammlung
    umgekehrt = dict(reversed(list(dateien.items())))
    assert testlauf.aufteilen(umgekehrt, dauern, 0.5, 3) == teile


def test_aufteilung_mit_einem_teil_und_mehr_teilen_als_dateien() -> None:
    assert testlauf.aufteilen({"b.py": 1, "a.py": 2}, {}, 1.0, 1) == [["a.py", "b.py"]]
    assert testlauf.aufteilen({"a.py": 1}, {}, 1.0, 3) == [["a.py"], [], []]


def test_jeder_teil_beginnt_mit_seinen_laengsten_dateien() -> None:
    """Issue #1113: Mit --no-loadscope-reorder gehen die Dateien in dieser Reihenfolge an die xdist-Worker."""
    dateien = {"a.py": 3, "b.py": 1, "c.py": 2, "d.py": 1, "e.py": 4}
    dauern = {"a.py": 10.0, "b.py": 300.0, "c.py": 5.0, "d.py": 80.0}
    for teil in testlauf.aufteilen(dateien, dauern, 2.0, 2):
        gewicht = testlauf.gewichte(dateien, dauern, 2.0)
        assert [gewicht[d] for d in teil] == sorted((gewicht[d] for d in teil), reverse=True)


class _Item:
    def __init__(self, nodeid: str) -> None:
        self.nodeid = nodeid


def test_laengste_zuerst_behaelt_die_reihenfolge_in_der_datei() -> None:
    items = [_Item(k) for k in ("a.py::t1", "b.py::t1", "a.py::t2", "c.py::t1", "b.py::t2")]
    geordnet = testlauf.laengste_zuerst(cast(Any, items), ["b.py", "a.py", "c.py"])
    assert [i.nodeid for i in geordnet] == ["b.py::t1", "b.py::t2", "a.py::t1", "a.py::t2", "c.py::t1"]


def test_migrationstests_nach_ihren_eigenen_laufzeiten(tmp_path: Path) -> None:
    """Issue #1113: Der Job Migrationstests teilt nach dem Abschnitt "migrationen", nicht nach den Teilen von "Test"."""
    datei = tmp_path / "testdauern.json"
    datei.write_text(
        json.dumps(
            {"je_test": 0.3, "dateien": {"a.py": 1.0}, "je_migrationstest": 80.0, "migrationen": {"a.py": 290.0}}
        ),
        encoding="utf-8",
    )
    assert testlauf.dauern_lesen(datei) == ({"a.py": 1.0}, 0.3)
    assert testlauf.dauern_lesen(datei, migrationen=True) == ({"a.py": 290.0}, 80.0)
    # Ältere Datei ohne Abschnitt: jede Datei zählt mit der angenommenen Dauer je Migrationstest
    datei.write_text(json.dumps({"je_test": 0.3, "dateien": {"a.py": 1.0}}), encoding="utf-8")
    assert testlauf.dauern_lesen(datei, migrationen=True) == ({}, testlauf.JE_MIGRATIONSTEST)


def test_gespeicherte_laufzeiten_nennen_die_migrationstests() -> None:
    dauern, je_test = testlauf.dauern_lesen(testlauf.DAUERN_DATEI, migrationen=True)
    assert dauern and je_test > 1


def test_gespeicherte_laufzeiten_decken_die_testdateien_ab() -> None:
    dauern, je_test = testlauf.dauern_lesen(testlauf.DAUERN_DATEI)
    assert testlauf.DAUERN_DATEI.is_file(), "mandari/testdauern.json fehlt (Grundlage von --teil)"
    assert je_test > 0 and dauern
    projekt = testlauf.DAUERN_DATEI.parent
    vorhanden = {
        p.relative_to(projekt).as_posix() for p in projekt.glob("**/tests/test_*.py") if ".venv" not in p.parts
    }
    # Fehlende Dateien zählen mit der mittleren Dauer; verschwundene Einträge dürfen nicht überwiegen
    assert len(set(dauern) - vorhanden) <= len(dauern) // 4, "testdauern.json veraltet: aus dem CI-Artefakt erneuern"


# --- Prüfung der Teile (scripts/ci_testteile.py) -----------------------------------------------------------


def _skript() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_testteile", SKRIPT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


ALLE = [f"apps/a/tests/test_{i}.py::test_{j}" for i in range(4) for j in range(3)]
MIGRATION = "apps/a/tests/test_0.py::test_0"


def _ablegen(ziel: Path, name: str, auswahl: str, teil: int, teile: int, ausgewaehlt: list[str]) -> None:
    kandidaten = [k for k in ALLE if k != MIGRATION] if auswahl == "not migrationen" else [MIGRATION]
    (ziel / name).mkdir(parents=True)
    daten: dict[str, Any] = {
        "auswahl": auswahl,
        "teil": teil,
        "teile": teile,
        "alle": ALLE,
        "migrationstests": [MIGRATION],
        "kandidaten": kandidaten,
        "ausgewaehlt": ausgewaehlt,
    }
    (ziel / name / "auswahl.json").write_text(json.dumps(daten), encoding="utf-8")
    ergebnis = {"ergebnisse": dict.fromkeys(ausgewaehlt, "bestanden"), "dauern": {"apps/a/tests/test_1.py": 2.0}}
    (ziel / name / "ergebnis.json").write_text(json.dumps(ergebnis), encoding="utf-8")


def _teile(ziel: Path, erster: list[str], zweiter: list[str]) -> None:
    _ablegen(ziel, "testteil-1", "not migrationen", 1, 2, erster)
    _ablegen(ziel, "testteil-2", "not migrationen", 2, 2, zweiter)


def test_pruefung_bestaetigt_vollstaendige_teile(tmp_path: Path) -> None:
    rest = [k for k in ALLE if k != MIGRATION]
    _teile(tmp_path, rest[:5], rest[5:])
    _ablegen(tmp_path, "testteil-migrationstests", "migrationen", 1, 1, [MIGRATION])

    fehler, zeilen, dauern, _ = _skript().pruefen(tmp_path, 2, True)

    assert fehler == []
    assert any(f"**{len(ALLE)}** von {len(ALLE)}" in zeile for zeile in zeilen)
    assert dauern == {"apps/a/tests/test_1.py": 2.0}
    # Laufzeiten der Migrationstests getrennt (Aufteilung ihres Jobs, Issue #1113)
    assert _skript().migrationsdauern(tmp_path) == ({"apps/a/tests/test_1.py": 2.0}, 1)
    ausgabe = tmp_path / "testdauern.json"
    assert (
        _skript().main(
            [str(tmp_path), "--teile", "2", "--migrationen-noetig", "true", "--dauern-ausgabe", str(ausgabe)]
        )
        == 0
    )
    daten = json.loads(ausgabe.read_text(encoding="utf-8"))
    assert daten["migrationen"] == {"apps/a/tests/test_1.py": 2.0} and daten["je_migrationstest"] == 2.0


def test_pruefung_findet_fehlende_doppelte_und_ausgelassene_tests(tmp_path: Path) -> None:
    rest = [k for k in ALLE if k != MIGRATION]
    _teile(tmp_path / "fehlt", rest[:5], rest[6:])
    _teile(tmp_path / "doppelt", rest[:6], rest[5:])
    _teile(tmp_path / "ohne_migration", rest[:5], rest[5:])

    assert any("in keinem Teil" in f for f in _skript().pruefen(tmp_path / "fehlt", 2, False)[0])
    assert any("in mehreren Teilen" in f for f in _skript().pruefen(tmp_path / "doppelt", 2, False)[0])
    assert _skript().pruefen(tmp_path / "ohne_migration", 2, False)[0] == []
    assert any("war nötig" in f for f in _skript().pruefen(tmp_path / "ohne_migration", 2, True)[0])
    assert any("Teile [1, 2] statt 1 bis 3" in f for f in _skript().pruefen(tmp_path / "ohne_migration", 3, False)[0])


def test_pruefung_findet_testdateien_in_mehreren_teilen(tmp_path: Path) -> None:
    """Issue #1113: Jeder Test lief genau einmal, test_2.py aber halb in Teil 1 und halb in Teil 2."""
    rest = [k for k in ALLE if k != MIGRATION]
    _teile(tmp_path, rest[:6], rest[6:])
    fehler = _skript().pruefen(tmp_path, 2, False)[0]
    assert len(fehler) == 1
    assert "Test: 1 Testdateien in mehreren Teilen" in fehler[0] and "apps/a/tests/test_2.py" in fehler[0]


MIGRATIONSTESTS = ["apps/m/tests/test_alt.py::test_m", "apps/m/tests/test_neu.py::test_m"]
NORMALE = ["apps/m/tests/test_normal.py::test_n"]


def _migrationsprotokolle(ziel: Path, teile: list[tuple[str, int, int, list[str], list[str]]]) -> None:
    """Ein Hauptteil und Teile der Migrationstests: (Modus, Teil, Teile, ausgewählt, als alt ausgelassen)."""
    alle = sorted(NORMALE + MIGRATIONSTESTS)
    protokolle: list[tuple[str, dict[str, Any]]] = [
        (
            "testteil-1",
            {"auswahl": "not migrationen", "teil": 1, "teile": 1, "kandidaten": NORMALE, "ausgewaehlt": NORMALE},
        )
    ]
    for modus, teil, anzahl, ausgewaehlt, alt in teile:
        protokolle.append(
            (
                f"testteil-migrationstests-{teil}",
                {
                    "auswahl": "migrationen",
                    "teil": teil,
                    "teile": anzahl,
                    "kandidaten": MIGRATIONSTESTS,
                    "migrationstests_modus": modus,
                    "alt_ausgelassen": alt,
                    "ausgewaehlt": ausgewaehlt,
                },
            )
        )
    for name, daten in protokolle:
        (ziel / name).mkdir(parents=True)
        daten |= {"alle": alle, "migrationstests": MIGRATIONSTESTS}
        (ziel / name / "auswahl.json").write_text(json.dumps(daten), encoding="utf-8")
        ergebnis = {"ergebnisse": dict.fromkeys(daten["ausgewaehlt"], "bestanden"), "dauern": {}}
        (ziel / name / "ergebnis.json").write_text(json.dumps(ergebnis), encoding="utf-8")


def test_pruefung_erwartet_alte_migrationstests_im_modus_neue_ausgelassen(tmp_path: Path) -> None:
    """Issue #1113: Im Pull Request gegen dev fehlen die alten Migrationstests erwartet, in allen Teilen gleich."""
    alt, neu = MIGRATIONSTESTS
    _migrationsprotokolle(tmp_path, [("neue", 1, 1, [neu], [alt])])
    fehler, zeilen, _, _ = _skript().pruefen(tmp_path, 1, True, migrationen_modus="neue")
    assert fehler == []
    assert any(z.startswith("| Migrationstests, alt (nur Nachtlauf") and "| 1 |" in z for z in zeilen)
    # Den Modus, den der Job "Geänderte Bereiche" gewählt hat, muss der Job auch genommen haben
    assert any("gewählt war 'alle'" in f for f in _skript().pruefen(tmp_path, 1, True, migrationen_modus="alle")[0])


@pytest.mark.parametrize(
    ("teile", "meldung"),
    [
        # Im Modus "alle" (Nachtlauf, Pull Request gegen main) fehlt keiner
        ([("alle", 1, 1, [MIGRATIONSTESTS[1]], [MIGRATIONSTESTS[0]])], "im Modus 'alle' 1 Tests ausgelassen"),
        # Ein Test weder ausgeführt noch als alt ausgelassen
        ([("neue", 1, 1, [], [MIGRATIONSTESTS[0]])], "0 Tests statt der 1 gekennzeichneten"),
        # Teile mit verschiedener Auswahl: in Teil 2 fehlt die Angabe, test_alt liefe dort doppelt bzw. gar nicht
        (
            [("neue", 1, 2, [MIGRATIONSTESTS[1]], [MIGRATIONSTESTS[0]]), ("neue", 2, 2, [], [])],
            "andere alte Migrationstests ausgelassen",
        ),
        ([("neue", 1, 2, MIGRATIONSTESTS, []), ("neue", 2, 2, [MIGRATIONSTESTS[1]], [])], "in mehreren Teilen"),
        ([("alle", 1, 2, MIGRATIONSTESTS, [])], "Teile [1] statt 1 bis 2"),
        ([("alle", 1, 1, MIGRATIONSTESTS, ["apps/x.py::test_x"])], "keine Migrationstests"),
    ],
)
def test_pruefung_findet_fehler_in_den_teilen_der_migrationstests(
    tmp_path: Path, teile: list[tuple[str, int, int, list[str], list[str]]], meldung: str
) -> None:
    _migrationsprotokolle(tmp_path, teile)
    fehler = _skript().pruefen(tmp_path, 1, True)[0]
    assert any(meldung in f for f in fehler), fehler


def test_pruefung_alle_migrationstests_in_vier_teilen(tmp_path: Path) -> None:
    alt, neu = MIGRATIONSTESTS
    _migrationsprotokolle(
        tmp_path, [("alle", 1, 4, [alt], []), ("alle", 2, 4, [neu], [])] + [("alle", n, 4, [], []) for n in (3, 4)]
    )
    assert _skript().pruefen(tmp_path, 1, True, migrationen_modus="alle")[0] == []


def test_pruefung_findet_testdateien_die_pytest_nicht_gesammelt_hat(tmp_path: Path) -> None:
    """Issue #1113: Eine Testdatei, die pytest nicht sammelt, liefe in keinem Teil, ohne dass es auffällt."""
    wurzel = tmp_path / "mandari"
    dateien = {
        **{f"apps/a/tests/test_{i}.py": "def test_0():\n    pass\n" for i in range(4)},
        "apps/a/tests/test_neu.py": "class TestNeu:\n    def test_x(self):\n        pass\n",
        # Keine Tests, kein Testdateiname, eigener Job, Verzeichnisse, in die pytest nicht absteigt
        "apps/a/tests/test_hilfe.py": "WERT = 1\n",
        "apps/a/tests/helfer.py": "def test_x():\n    pass\n",
        "tests_e2e/test_browser.py": "def test_x():\n    pass\n",
        "tests_fuzz/test_eingaben.py": "def test_x():\n    pass\n",
        "tests_dms/test_nachweis.py": "def test_x():\n    pass\n",
        "node_modules/paket/test_y.py": "def test_x():\n    pass\n",
        ".venv/lib/test_z.py": "def test_x():\n    pass\n",
    }
    for name, inhalt in dateien.items():
        (wurzel / name).parent.mkdir(parents=True, exist_ok=True)
        (wurzel / name).write_text(inhalt, encoding="utf-8")
    rest = [k for k in ALLE if k != MIGRATION]
    _teile(tmp_path / "teile", rest[:5], rest[5:])

    fehler = _skript().pruefen(tmp_path / "teile", 2, False, wurzel)[0]
    assert len(fehler) == 1
    assert "1 Testdateien hat pytest nicht gesammelt" in fehler[0] and "apps/a/tests/test_neu.py" in fehler[0]
    argumente = [str(tmp_path / "teile"), "--teile", "2", "--testwurzel", str(wurzel)]
    assert _skript().main(argumente) == 1
    (wurzel / "apps/a/tests/test_neu.py").unlink()
    assert _skript().main(argumente) == 0
