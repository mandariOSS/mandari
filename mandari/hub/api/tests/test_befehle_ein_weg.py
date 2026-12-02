# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ein Weg je Befehl (Issue #1588, ``docs/adr/20261128-api-first-ohne-ausnahme.md``, Punkt 2).

Für **jeden** Befehl, den die Installation freigibt, laufen

1. der Aufruf aus der eigenen Oberfläche (``ausfuehren`` im selben Prozess),
2. derselbe Aufruf über HTTP mit der Browser-Sitzung (JavaScript der Oberfläche) und
3. derselbe Aufruf über HTTP mit einem Access-Token im Namen der Person (eigene Oberfläche oder Dienst Dritter)

durch denselben Eintrag im Dispatcher, mit demselben Befehl (Name, Version, Inhalt, Mandant, Auslöser) und derselben
Quittung (Inhalts-Hash). Der Eintrag gehört dem Paket, das der Vertrag als ``x-owner`` nennt. Im Test steht ein Spion
an der Stelle der Fachfunktion; was die Fachfunktion selbst tut, prüfen die Tests der Module. Als Inhalt dient das
erste Beispiel des Vertrags.

Dazu statisch: Kein Code außerhalb des eigenen Moduls ruft eine Fachfunktion direkt auf. Ein direkter Aufruf wäre ein
zweiter Weg ohne Vertragsprüfung, Rechte, Idempotenz und Quittung.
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
#: Wurzel des Django-Projekts (``mandari/``)
WURZEL = Path(__file__).resolve().parents[3]
#: Pakete, deren Code die statische Prüfung liest
PAKETE = ("apps", "hub", "insight_core", "mandari")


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

    # Der Eintrag im Dispatcher gehört dem Eigentümer des Vertrags (A6)
    fachfunktion = inspect.unwrap(dispatcher.handlers[(name, version)])
    eigentuemer = str(vertrag["x-owner"])
    assert fachfunktion.__module__ == eigentuemer or fachfunktion.__module__.startswith(f"{eigentuemer}."), (
        f"{name}: Handler in {fachfunktion.__module__}, der Vertrag nennt {eigentuemer}"
    )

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
    """Modul -> Namen der Fachfunktionen darin (alles, was der Dispatcher hinter einem Handler aufruft)."""
    gefunden: dict[str, set[str]] = defaultdict(set)
    for handler in get_dispatcher().handlers.values():
        funktion = inspect.unwrap(handler)
        if "." not in funktion.__qualname__:
            gefunden[funktion.__module__].add(funktion.__name__)
    return {modul: frozenset(namen) for modul, namen in gefunden.items()}


def _quellen() -> Iterator[Path]:
    for paket in PAKETE:
        for pfad in sorted((WURZEL / paket).rglob("*.py")):
            teile = pfad.relative_to(WURZEL).parts
            if "tests" in teile or "migrations" in teile or pfad.name.startswith("test_") or pfad.name == "conftest.py":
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


def direkte_aufrufe(pfad: Path, fachfunktionen: dict[str, frozenset[str]]) -> list[str]:
    """Verweise auf Fachfunktionen fremder Module in einer Quelldatei, als ``Datei:Zeile Modul.Funktion``."""
    modul, paket = _modul(pfad)
    baum = ast.parse(pfad.read_text(encoding="utf-8"), filename=str(pfad))
    module: dict[str, str] = {}
    funktionen: dict[str, str] = {}
    treffer: list[tuple[int, str]] = []
    for knoten in ast.walk(baum):
        if isinstance(knoten, ast.Import):
            for alias in knoten.names:
                if alias.asname and alias.name in fachfunktionen:
                    module[alias.asname] = alias.name
        elif isinstance(knoten, ast.ImportFrom):
            quelle = _absolut(modul, paket, knoten.level, knoten.module or "")
            for alias in knoten.names:
                gebunden = alias.asname or alias.name
                if f"{quelle}.{alias.name}" in fachfunktionen:
                    module[gebunden] = f"{quelle}.{alias.name}"
                elif alias.name in fachfunktionen.get(quelle, ()):
                    funktionen[gebunden] = f"{quelle}.{alias.name}"
                    treffer.append((knoten.lineno, f"{quelle}.{alias.name}"))
    for knoten in ast.walk(baum):
        if (
            isinstance(knoten, ast.Attribute)
            and isinstance(knoten.value, ast.Name)
            and knoten.value.id in module
            and knoten.attr in fachfunktionen[module[knoten.value.id]]
        ):
            treffer.append((knoten.lineno, f"{module[knoten.value.id]}.{knoten.attr}"))
        elif isinstance(knoten, ast.Name) and isinstance(knoten.ctx, ast.Load) and knoten.id in funktionen:
            treffer.append((knoten.lineno, funktionen[knoten.id]))
    datei = pfad.relative_to(WURZEL).as_posix()
    return [f"{datei}:{zeile} {ziel}" for zeile, ziel in sorted(set(treffer)) if ziel.rsplit(".", 1)[0] != modul]


def test_fachfunktionen_ruft_nur_der_dispatcher() -> None:
    fachfunktionen = _fachfunktionen()
    assert fachfunktionen, "keine Fachfunktionen gefunden"
    gefunden = [eintrag for pfad in _quellen() for eintrag in direkte_aufrufe(pfad, fachfunktionen)]
    assert not gefunden, (
        "Diese Stellen rufen eine Fachfunktion an Dispatcher und Rechteprüfung vorbei auf; bitte den Befehl senden "
        "(ausfuehren in Views, InProcessClient/dispatch sonst):\n" + "\n".join(gefunden)
    )


def test_die_pruefung_erkennt_direkte_aufrufe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Selbsttest mit einer kleinen Paketstruktur: Modul-Import, Funktions-Import, relativ und absolut."""
    monkeypatch.setattr(sys.modules[__name__], "WURZEL", tmp_path)
    views = tmp_path / "apps" / "x" / "views"
    views.mkdir(parents=True)
    (views / "seite.py").write_text(
        "from ..befehle import bereich as befehle\n"
        "from apps.x.befehle.bereich import anlegen as direkt\n"
        "from ..befehle.bereich import NAME\n"
        "def view(request):\n"
        "    befehle.anlegen(None)\n"
        "    direkt(None)\n"
        "    return befehle.NAME, NAME\n",
        encoding="utf-8",
    )
    fachfunktionen = {"apps.x.befehle.bereich": frozenset({"anlegen"})}

    gefunden = direkte_aufrufe(views / "seite.py", fachfunktionen)

    assert gefunden == [
        "apps/x/views/seite.py:2 apps.x.befehle.bereich.anlegen",
        "apps/x/views/seite.py:5 apps.x.befehle.bereich.anlegen",
        "apps/x/views/seite.py:6 apps.x.befehle.bereich.anlegen",
    ]
