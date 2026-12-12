# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ein Weg je Befehl (Issue #1588, ``docs/adr/20261128-api-first-ohne-ausnahme.md``, Punkt 2).

Für **jeden** Befehl, den die Installation freigibt, laufen

1. der Aufruf aus der eigenen Oberfläche (``ausfuehren`` im selben Prozess),
2. derselbe Aufruf über HTTP mit der Browser-Sitzung (JavaScript der Oberfläche) und
3. derselbe Aufruf über HTTP mit einem Access-Token im Namen der Person (eigene Oberfläche oder Dienst Dritter)

bis zu demselben Eintrag im Dispatcher, mit demselben Befehl (Name, Version, Inhalt, Mandant, Auslöser) und derselben
Quittung (Inhalts-Hash). Als Inhalt dient das erste Beispiel des Vertrags. Im Test steht ein Spion an der Stelle des
Handlers, also auch an der Stelle seiner Prüfungen von Mandant, Person und Rechten: Geprüft wird der Weg bis zum
Handler, nicht was er entscheidet. Was er entscheidet, prüfen die Tests der Module; Befehle nur für Personen
(``nur_person``) etwa lehnt der echte Handler über ein Access-Token mit 403 ab. Dass der Handler im Paket des
Eigentümers (``x-owner``) liegt, erzwingt schon die Registrierung (``Dispatcher.register``).

Dazu statisch: Kein Code außerhalb des eigenen Moduls verweist auf eine Fachfunktion (die Funktion hinter einem
Handler), weder per Import noch per Aufruf. Ein direkter Aufruf wäre ein zweiter Weg ohne Vertragsprüfung, Rechte,
Idempotenz und Quittung. Was die Fachfunktion ihrerseits aufruft (Dienste), erfasst diese Prüfung nicht.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import sys
import uuid
from collections import defaultdict
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any, cast

import pytest
from django.core.cache import cache as django_cache
from django.test import Client, RequestFactory

from apps.accounts.models import User
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.tests.factories import UserFactory
from hub.api.openapi import befehle as beschreibung
from hub.commands import Command, HandlerResult, ausfuehren, get_dispatcher, tenant_area
from hub.commands import exposure as exposure_modul
from hub.commands.channel import OBERFLAECHE, SCHNITTSTELLE, Channel, current_channel

pytestmark = pytest.mark.django_db

KURZNAME = "musterstadt"
MANDANT_ID = uuid.UUID("7a1c2e3d-4b5f-4c6d-8e7f-9a0b1c2d3e4f")
#: Wurzel des Django-Projekts (``mandari/``); die statische Prüfung liest jedes Paket darin
WURZEL = Path(__file__).resolve().parents[3]
#: Verzeichnisse, die die statische Prüfung nie liest
OHNE: frozenset[str] = frozenset({"tests", "tests_e2e", "migrations", "node_modules", "static", "staticfiles"})


def _freigaben() -> list[tuple[str, int]]:
    return list(get_dispatcher().exposures)


@pytest.fixture
def person() -> User:
    user = cast(User, UserFactory(email="ein-weg@example.org"))  # type: ignore[no-untyped-call]
    enable_2fa(user)
    return user


@pytest.fixture
def anbieter() -> Iterator[None]:
    django_cache.clear()
    with h.eingeschaltet():
        yield
    django_cache.clear()


@pytest.mark.usefixtures("anbieter")
@pytest.mark.parametrize(("name", "version"), _freigaben())
def test_oberflaeche_und_schnittstelle_laufen_durch_denselben_handler(
    name: str, version: int, person: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    dispatcher = get_dispatcher()
    freigabe = dispatcher.exposure(name, version)
    assert freigabe is not None
    bereich = tenant_area(freigabe.area)
    assert bereich is not None, f"Mandantenbereich {freigabe.area} nicht angemeldet"
    vertrag = dispatcher.registry.get(name, version).schema
    aufrufe: list[tuple[Command, Channel]] = []

    def spion(command: Command) -> HandlerResult:
        aufrufe.append((command, current_channel()))
        return HandlerResult(reference=f"spion-{len(aufrufe)}")

    monkeypatch.setitem(dispatcher._handlers, (name, version), spion)
    monkeypatch.setitem(
        exposure_modul._TENANT_AREAS,
        bereich.key,
        dataclasses.replace(bereich, resolve=lambda slug: MANDANT_ID if slug == KURZNAME else None),
    )
    inhalt = vertrag["examples"][0]
    adresse = beschreibung.command_path(freigabe.area, name, version).replace("{mandant}", KURZNAME)

    # 1. Oberfläche im selben Prozess
    anfrage = RequestFactory().post("/oberflaeche/", {})
    anfrage.user = person
    ergebnis = ausfuehren(anfrage, name, inhalt, mandant=f"{bereich.kind}:{MANDANT_ID}", version=version)
    assert ergebnis.ok, ergebnis.problem

    # 2. HTTP mit der Browser-Sitzung
    sitzung = Client()
    sitzung.force_login(person)
    ueber_sitzung = _senden(sitzung, adresse, inhalt, "schluessel-sitzung")

    # 3. HTTP mit einem Access-Token im Namen der Person
    scope = freigabe.scopes[0]
    anwendung = h.anwendung(name="Eigene Oberfläche", scopes=["openid", scope])[0]
    token = h.access_token(anwendung, person, scope=f"openid {scope}")
    ueber_token = _senden(Client(), adresse, inhalt, "schluessel-token", Authorization=f"Bearer {token}")

    assert len(aufrufe) == 3, "Jeder Weg erreicht den Handler genau einmal"
    befehle = [(c.name, c.version, dict(c.body), c.tenant_ref, c.actor_ref) for c, _weg in aufrufe]
    assert befehle == [(name, version, inhalt, f"{bereich.kind}:{MANDANT_ID}", f"user:{person.pk}")] * 3
    assert [weg for _command, weg in aufrufe] == [
        Channel(OBERFLAECHE),
        Channel(OBERFLAECHE),
        Channel(SCHNITTSTELLE, client_id=anwendung.client_id),
    ]
    assert ergebnis.quittung is not None
    assert {ergebnis.quittung.content_hash, ueber_sitzung["content_hash"], ueber_token["content_hash"]} == {
        ergebnis.quittung.content_hash
    }


def _senden(client: Client, adresse: str, inhalt: Any, schluessel: str, **kopf: str) -> dict[str, Any]:
    response = client.post(
        adresse, data=inhalt, content_type="application/json", headers={"Idempotency-Key": schluessel, **kopf}
    )
    assert response.status_code == 201, response.content
    return cast(dict[str, Any], response.json())


# =============================================================================
# Kein zweiter Weg: Fachfunktionen ruft nur der Dispatcher
# =============================================================================


@cache
def _fachfunktionen() -> dict[str, frozenset[str]]:
    """
    Modul -> Namen, unter denen es Fachfunktionen bindet (die Funktion hinter jedem Handler des Dispatchers).

    Gesucht wird die Funktion selbst unter den Namen ihres Moduls, nicht ihr ``__name__``: Helfer dürfen Funktionen
    umbenennen oder unter mehreren Namen binden.
    """
    gefunden: dict[str, set[str]] = defaultdict(set)
    for handler in get_dispatcher().handlers.values():
        funktion = inspect.unwrap(handler)
        namen = {name for name, wert in vars(sys.modules[funktion.__module__]).items() if wert is funktion}
        gefunden[funktion.__module__].update(namen)
    return {modul: frozenset(namen) for modul, namen in gefunden.items() if namen}


def _quellen() -> Iterator[Path]:
    """Alle Quelldateien der Pakete unter ``WURZEL``, ohne Tests, Migrationen und Bauteile der Oberfläche."""
    for paket in sorted(p for p in WURZEL.iterdir() if (p / "__init__.py").is_file() and p.name not in OHNE):
        for pfad in sorted(paket.rglob("*.py")):
            teile = set(pfad.relative_to(WURZEL).parts)
            if teile & OHNE or pfad.name.startswith("test_") or pfad.name == "conftest.py":
                continue
            yield pfad


def _modul(pfad: Path) -> tuple[str, bool]:
    teile = list(pfad.relative_to(WURZEL).with_suffix("").parts)
    paket = teile[-1] == "__init__"
    return ".".join(teile[:-1] if paket else teile), paket


def _absolut(modul: str, paket: bool, ebene: int, name: str) -> str:
    """Ziel eines Imports (auch relativ: ``from ..befehle import x``)."""
    if ebene == 0:
        return name
    basis = modul.split(".") if paket else modul.split(".")[:-1]
    basis = basis[: len(basis) - (ebene - 1)]
    return ".".join([*basis, name] if name else basis)


def _punktname(knoten: ast.expr, bindungen: dict[str, str]) -> str | None:
    """Voller Punktname eines Ausdrucks ``a.b.c`` über die Bindungen der Importe, sonst ``None``."""
    if isinstance(knoten, ast.Name):
        return bindungen.get(knoten.id)
    if isinstance(knoten, ast.Attribute):
        wurzel = _punktname(knoten.value, bindungen)
        return f"{wurzel}.{knoten.attr}" if wurzel else None
    return None


def _ist_fachfunktion(punktname: str, fachfunktionen: dict[str, frozenset[str]]) -> bool:
    modul, _, name = punktname.rpartition(".")
    return name in fachfunktionen.get(modul, ())


def direkte_aufrufe(pfad: Path, fachfunktionen: dict[str, frozenset[str]]) -> list[str]:
    """
    Verweise auf Fachfunktionen fremder Module in einer Quelldatei, als ``Datei:Zeile Modul.Funktion``.

    Löst jede Kette ``a.b.c`` über die Importe der Datei zu einem vollen Punktnamen auf: ``import a.b.c`` (bindet
    ``a``), ``import a.b.c as x``, ``from a.b import c`` (auch relativ, auch über das Elternpaket wie
    ``from apps.session import befehle`` mit ``befehle.textbausteine.anlegen``). Ein Sternimport aus einem Modul mit
    Fachfunktionen zählt selbst als Verweis.
    """
    modul, paket = _modul(pfad)
    baum = ast.parse(pfad.read_text(encoding="utf-8"), filename=str(pfad))
    bindungen: dict[str, str] = {}
    treffer: list[tuple[int, str]] = []
    for knoten in ast.walk(baum):
        if isinstance(knoten, ast.Import):
            for alias in knoten.names:
                if alias.asname:
                    bindungen[alias.asname] = alias.name
                else:
                    wurzel = alias.name.split(".", 1)[0]
                    bindungen[wurzel] = wurzel
        elif isinstance(knoten, ast.ImportFrom):
            quelle = _absolut(modul, paket, knoten.level, knoten.module or "")
            for alias in knoten.names:
                if alias.name == "*":
                    if quelle in fachfunktionen:
                        treffer.append((knoten.lineno, f"{quelle}.*"))
                    continue
                ziel = f"{quelle}.{alias.name}"
                bindungen[alias.asname or alias.name] = ziel
                if _ist_fachfunktion(ziel, fachfunktionen):
                    treffer.append((knoten.lineno, ziel))
    for knoten in ast.walk(baum):
        if isinstance(knoten, (ast.Name, ast.Attribute)) and isinstance(knoten.ctx, ast.Load):
            verweis = _punktname(knoten, bindungen)
            if verweis and _ist_fachfunktion(verweis, fachfunktionen):
                treffer.append((knoten.lineno, verweis))
    datei = pfad.relative_to(WURZEL).as_posix()
    return [f"{datei}:{zeile} {ziel}" for zeile, ziel in sorted(set(treffer)) if ziel.rsplit(".", 1)[0] != modul]


def test_fachfunktionen_ruft_nur_der_dispatcher() -> None:
    fachfunktionen = _fachfunktionen()
    assert fachfunktionen, "keine Fachfunktionen gefunden"
    quellen = list(_quellen())
    assert {pfad.relative_to(WURZEL).parts[0] for pfad in quellen} >= {"apps", "hub", "insight_core", "insight_sync"}
    gefunden = [eintrag for pfad in quellen for eintrag in direkte_aufrufe(pfad, fachfunktionen)]
    assert not gefunden, (
        "Diese Stellen rufen eine Fachfunktion an Dispatcher und Rechteprüfung vorbei auf; bitte den Befehl senden "
        "(ausfuehren in Views, InProcessClient/dispatch sonst):\n" + "\n".join(gefunden)
    )


def test_die_pruefung_erkennt_direkte_aufrufe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Selbsttest: Modul- und Funktionsimport, relativ und absolut, Punktketten, Elternpaket, Sternimport."""
    monkeypatch.setattr(sys.modules[__name__], "WURZEL", tmp_path)
    views = tmp_path / "apps" / "x" / "views"
    views.mkdir(parents=True)
    (views / "seite.py").write_text(
        "import apps.x.befehle.bereich\n"
        "import apps.x.befehle.bereich as voll\n"
        "from ..befehle import bereich as befehle\n"
        "from apps.x.befehle.bereich import anlegen as direkt\n"
        "from ..befehle.bereich import NAME\n"
        "from apps.x import befehle as paket\n"
        "from apps.x.befehle.bereich import *\n"
        "def view(request):\n"
        "    befehle.anlegen(None)\n"
        "    direkt(None)\n"
        "    apps.x.befehle.bereich.anlegen(None)\n"
        "    voll.anlegen(None)\n"
        "    paket.bereich.anlegen(None)\n"
        "    return befehle.NAME, NAME, voll.NAME, apps.x.befehle.bereich.NAME\n",
        encoding="utf-8",
    )
    (views / "__init__.py").write_text("", encoding="utf-8")
    fachfunktionen = {"apps.x.befehle.bereich": frozenset({"anlegen"})}

    gefunden = direkte_aufrufe(views / "seite.py", fachfunktionen)

    assert gefunden == [
        "apps/x/views/seite.py:4 apps.x.befehle.bereich.anlegen",
        "apps/x/views/seite.py:7 apps.x.befehle.bereich.*",
        "apps/x/views/seite.py:9 apps.x.befehle.bereich.anlegen",
        "apps/x/views/seite.py:10 apps.x.befehle.bereich.anlegen",
        "apps/x/views/seite.py:11 apps.x.befehle.bereich.anlegen",
        "apps/x/views/seite.py:12 apps.x.befehle.bereich.anlegen",
        "apps/x/views/seite.py:13 apps.x.befehle.bereich.anlegen",
    ]
    # Im eigenen Modul ist ein Verweis kein zweiter Weg
    eigen = tmp_path / "apps" / "x" / "befehle"
    eigen.mkdir(parents=True)
    (eigen / "bereich.py").write_text("def anlegen(k):\n    return anlegen\n", encoding="utf-8")
    assert direkte_aufrufe(eigen / "bereich.py", fachfunktionen) == []
