# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was die Seiten des Sitzungsdienstes je Rolle anbieten (Issues #944, #1773).

Dieses Modul liest, was eine Seite anbietet: Links, Formulare mit Methode, Ziel und
Feldern, htmx-Aufrufe, Adressen für Skripte. Darüber hinaus gehören zur Aktion:

- feste Werte (versteckte Felder, Knöpfe mit ``name``/``value``), dazu die **Optionen** von Auswahlfeldern
  (``<select>``) und die Werte von Options- und Ankreuzfeldern als ``name∈a|b|c``

und je Aktion ihre Merkmale:

- Rückfrage: ``data-confirm``, ``data-confirm-*`` und ``hx-confirm`` mit ihrem Text (Leerraum zusammengefasst)
- ``data-prompt`` mit dem Feld, in das die Antwort geht
- ``data-submit-once`` am Formular (nur einmal absenden)
- ``disabled`` an einem Absendeknopf des Formulars bzw. am Element selbst (gesperrte Aktion)
- htmx: ``hx-target``, ``hx-include``, ``hx-swap`` mit Wert

``angebot_je_rolle`` ruft Seiten für jede Rolle ab und prüft, dass jeder Link für sie erreichbar ist: kein Knopf führt
auf eine verbotene oder fehlende Seite. Was der Bestand zeigen muss, prüfen die Testdateien selbst (``gezeigt``).

Kein Testmodul (kein ``test_``-Präfix); die Testdateien zu den Seiten importieren daraus.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from html.parser import HTMLParser
from typing import Any, cast
from urllib.parse import parse_qsl, urlsplit

from django.test import Client

from apps.common.api.idempotency import FORM_FIELD
from apps.common.feldverschluesselung import pks_wo
from apps.common.tests.factories import UserFactory
from apps.session.models import (
    SessionRole,
    SessionTenant,
    SessionTenantGroup,
    SessionTenantGroupMembership,
    SessionUser,
)

#: Eine Aktion: Methode (GET, POST, … oder SKRIPT), Adresse und Felder
Aktion = tuple[str, str, tuple[str, ...]]
_HX = ("get", "post", "put", "patch", "delete")
#: Felder mit festem Wert: der Wert gehört zur Aktion (``restore=1`` hebt eine Absetzung auf, ``reason`` setzt ab)
_FESTE_WERTE = {"hidden", "submit", "button"}
_SKRIPT_ADRESSE = re.compile(r"""["'](/session/[^"'\s]+)["']""")


def _intern(adresse: str) -> bool:
    """Adresse dieser Anwendung (auch nur Anfrageparameter wie ``?page=2``), keine Dateien aus static/media."""
    return adresse.startswith("?") or (
        adresse.startswith("/") and not adresse.startswith(("//", "/static/", "/media/"))
    )


def _hx_werte(roh: str) -> tuple[str, ...]:
    try:
        werte = json.loads(roh) if roh else {}
    except ValueError:
        return (roh,)
    return tuple(sorted(f"{k}={v}" for k, v in werte.items())) if isinstance(werte, dict) else (roh,)


#: Felder, die jede Darstellung neu füllt (CSRF, Idempotenzschlüssel eines Befehls, #1588); sie zählen nicht zum Vergleich
SCHUTZFELDER = frozenset({"csrfmiddlewaretoken", FORM_FIELD})


class _Aktionen(HTMLParser):
    """
    Was eine Seite anbietet, als Menge von Aktionen: Links (GET), Formulare mit Methode, Ziel und Feldern (feste Werte
    mit Wert, Eingaben nur mit Namen), htmx-Aufrufe mit Methode und ``hx-vals`` sowie Adressen für Skripte (``data-*``,
    Adressen in Skripten). So unterscheiden sich etwa „Absetzen“ und „Absetzung aufheben“ (dieselbe Adresse).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.aktionen: set[Aktion] = set()
        self._formular: tuple[str, str] | None = None
        self._felder: set[str] = set()
        self._im_skript = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {name: wert or "" for name, wert in attrs}
        hx = next(((verb.upper(), a[f"hx-{verb}"]) for verb in _HX if a.get(f"hx-{verb}")), None)
        if tag == "a" and _intern(a.get("href", "")):
            self.aktionen.add(("GET", a["href"], ()))
        if hx and tag != "form" and _intern(hx[1]):
            self.aktionen.add((hx[0], hx[1], _hx_werte(a.get("hx-vals", ""))))
        for name, wert in a.items():
            if name.startswith("data-") and wert.startswith("/session/"):
                self.aktionen.add(("SKRIPT", wert, ()))
        if tag == "form":
            self._formular = hx or (a.get("method", "get").upper(), a.get("action", ""))
            self._felder = set()
        elif self._formular and tag in ("input", "select", "textarea", "button") and a.get("name"):
            name = a["name"]
            typ = a.get("type", "submit" if tag == "button" else "text").lower()
            if name not in SCHUTZFELDER:
                fest = tag in ("input", "button") and typ in _FESTE_WERTE
                self._felder.add(f"{name}={a.get('value', '')}" if fest else name)
        self._im_skript = tag == "script"

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self._formular:
            self.aktionen.add((*self._formular, tuple(sorted(self._felder))))
            self._formular = None
        if tag == "script":
            self._im_skript = False

    def handle_data(self, data: str) -> None:
        if self._im_skript:
            self.aktionen.update(("SKRIPT", adresse, ()) for adresse in _SKRIPT_ADRESSE.findall(data))


def _aktionen(antwort: Any) -> set[Aktion]:
    leser = _Aktionen()
    leser.feed(antwort.content.decode())
    leser.close()
    return leser.aktionen


def _client(
    tenant: SessionTenant,
    rolle: str | None,
    *,
    auch: tuple[SessionTenant, ...] = (),
    leitstelle: SessionTenantGroup | None = None,
) -> Client:
    """Angemeldetes Konto mit ``rolle`` im Mandanten; ``auch`` und ``leitstelle`` für Mandantenwechsel und Leitstelle."""
    user = cast(Any, UserFactory)()
    for raum in (tenant, *auch):
        session_user = SessionUser.objects.create(user=user, tenant=raum)
        if rolle:
            session_user.roles.add(
                SessionRole.objects.get(
                    pk__in=pks_wo(SessionRole.objects.filter(tenant=raum), "name", lambda w: w == (rolle))
                )
            )
    if leitstelle is not None:
        SessionTenantGroupMembership.objects.create(group=leitstelle, user=user)
    client = Client()
    client.force_login(user)
    return client


#: Antworten eines erreichbaren Links; 204: nichts Neues seit dem gezeigten Stand (Cockpit)
ERREICHBAR = (200, 204, 301, 302)

#: Merkmal einer Aktion, etwa ``data-confirm=Wirklich löschen?`` oder ``hx-target=closest li``
Merkmal = str
#: Aktionen einer Seite mit ihren Merkmalen
Aktionen = dict[Aktion, set[Merkmal]]

_LEER = re.compile(r"\s+")
#: Merkmale mit Wert (Text der Rückfrage, Ziel von htmx …)
_MIT_WERT = ("data-confirm", "hx-confirm", "hx-target", "hx-include", "hx-swap")


def rollen() -> list[str]:
    """
    Die sechs Fach- und Kontrollrollen (``BASE_ROLES``, ``CONTROL_ROLES``). Die mitgelieferten Rollen der Verwaltung
    (``VERWALTUNG_ROLES``, #775) mischen nur dieselben Häkchen; sie brächten hier keine neue Lage, nur Laufzeit.
    """
    return [definition["name"] for definition in {**SessionRole.BASE_ROLES, **SessionRole.CONTROL_ROLES}.values()]


def _merkmale(attrs: dict[str, str]) -> set[Merkmal]:
    """Merkmale eines Elements: Rückfrage mit Text, Abfrage, einmal absenden, gesperrt, htmx-Ziel."""
    merkmale: set[Merkmal] = set()
    for name, wert in attrs.items():
        if name.startswith(_MIT_WERT):
            merkmale.add(f"{name}={_LEER.sub(' ', wert).strip()}")
        elif name == "data-prompt-field":
            merkmale.add(f"data-prompt={wert}")
        elif name == "data-prompt":
            merkmale.add(f"data-prompt-frage={_LEER.sub(' ', wert).strip()}")
        elif name == "data-submit-once":
            merkmale.add(name)
    if "disabled" in attrs:
        merkmale.add("disabled")
    return merkmale


def _gleich(aktion: Aktion) -> Aktion:
    """Anfrageparameter in fester Reihenfolge (``{% querystring %}`` ordnet sie anders als handgebaute Links)."""
    methode, adresse, felder = aktion
    teile = urlsplit(adresse)
    if not teile.query:
        return aktion
    parameter = "&".join(f"{k}={v}" for k, v in sorted(parse_qsl(teile.query, keep_blank_values=True)))
    return methode, f"{teile.path}?{parameter}", felder


class _AktionenMitMerkmalen(_Aktionen):
    """``_Aktionen`` mit Optionen der Auswahlfelder und den Merkmalen je Aktion (vereinigt über gleiche Aktionen)."""

    def __init__(self) -> None:
        super().__init__()
        self.merkmale: Aktionen = {}
        self._formular_merkmale: set[Merkmal] = set()
        self._optionen: dict[str, set[str]] = {}
        self._auswahl: str | None = None
        self._option: list[str] | None = None

    def _merke(self, aktion: Aktion, merkmale: Iterable[Merkmal]) -> None:
        self.merkmale.setdefault(_gleich(aktion), set()).update(merkmale)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {name: wert or "" for name, wert in attrs}
        im_formular = self._formular is not None
        super().handle_starttag(tag, attrs)
        merkmale = _merkmale(a)
        hx = next(((verb.upper(), a[f"hx-{verb}"]) for verb in _HX if a.get(f"hx-{verb}")), None)
        if tag == "a" and _intern(a.get("href", "")):
            self._merke(("GET", a["href"], ()), merkmale)
        if hx and tag != "form" and _intern(hx[1]):
            self._merke((hx[0], hx[1], _hx_werte(a.get("hx-vals", ""))), merkmale)
        for name, wert in a.items():
            if name.startswith("data-") and wert.startswith("/session/"):
                self._merke(("SKRIPT", wert, ()), merkmale)
        if tag == "form":
            self._formular_merkmale = set(merkmale)
            self._optionen = {}
        elif not im_formular:
            return
        elif tag == "select" and a.get("name"):
            self._auswahl = a["name"]
            self._optionen.setdefault(a["name"], set())
        elif tag == "option" and self._auswahl is not None:
            if "value" in a:
                self._optionen[self._auswahl].add(a["value"])
            else:
                self._option = []
        elif tag == "input" and a.get("type", "").lower() in ("radio", "checkbox") and a.get("name"):
            self._optionen.setdefault(a["name"], set()).add(a.get("value", "on"))
        if im_formular and tag in ("button", "input"):
            typ = a.get("type", "submit" if tag == "button" else "text").lower()
            if typ in ("submit", "image"):
                # Rückfrage oder Sperre am Absendeknopf gilt für das Formular
                self._formular_merkmale |= merkmale

    def handle_endtag(self, tag: str) -> None:
        if tag == "option" and self._option is not None and self._auswahl is not None:
            self._optionen[self._auswahl].add(_LEER.sub(" ", "".join(self._option)).strip())
            self._option = None
        elif tag == "select":
            self._auswahl = None
        elif tag == "form" and self._formular:
            for name, werte in self._optionen.items():
                if name in self._felder:
                    self._felder.discard(name)
                    self._felder.add(f"{name}∈{'|'.join(sorted(werte))}")
            self._merke((*self._formular, tuple(sorted(self._felder))), self._formular_merkmale)
            self._formular_merkmale = set()
            self._optionen = {}
        super().handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._option is not None:
            self._option.append(data)
        if self._im_skript:
            for adresse in _SKRIPT_ADRESSE.findall(data):
                self._merke(("SKRIPT", adresse, ()), ())
        super().handle_data(data)


def aktionen(html: str | bytes | Any) -> Aktionen:
    """Aktionen einer Antwort (oder von HTML) mit ihren Merkmalen; Anfrageparameter ohne Reihenfolge."""
    if hasattr(html, "content"):
        html = html.content
    if isinstance(html, bytes):
        html = html.decode()
    leser = _AktionenMitMerkmalen()
    leser.feed(html)
    leser.close()
    return leser.merkmale


def angebot_je_rolle(
    tenant: SessionTenant,
    seiten: dict[str, str],
    *,
    rollen_liste: Iterable[str] | None = None,
    client_fuer: Callable[[SessionTenant, str], Client] = _client,
    vorher: Callable[[str, str], None] | None = None,
) -> tuple[list[str], Aktionen]:
    """
    Jede Seite aus ``seiten`` (Name → Adresse) für jede Rolle abrufen. Eine Seite antwortet mit 200 oder verweigert den
    Zugriff (403, 404); jeder Link darauf ist für dieselbe Rolle erreichbar (``ERREICHBAR``).

    Liefert die Fehlstellen („Rolle/Seite: …“) und alles, was die Seiten gezeigt haben (für die Prüfung, dass der
    Bestand die erwarteten Aktionen wirklich zeigt). ``vorher(rolle, name)`` kann den Bestand vor jedem Abruf in einen
    bestimmten Zustand bringen.
    """
    fehlt: list[str] = []
    gesehen: Aktionen = {}
    for rolle in rollen_liste or rollen():
        client = client_fuer(tenant, rolle)
        erreichbar: dict[str, bool] = {}
        for name, adresse in seiten.items():
            if vorher is not None:
                vorher(rolle, name)
            antwort = client.get(adresse)
            if antwort.status_code != 200:
                if antwort.status_code not in (403, 404):
                    fehlt.append(f"{rolle}/{name}: Status {antwort.status_code}")
                continue
            for aktion, merkmale in aktionen(antwort).items():
                gesehen.setdefault(aktion, set()).update(merkmale)
                methode, ziel, felder = aktion
                if methode != "GET" or felder or ziel.startswith("?"):
                    continue
                if ziel not in erreichbar:
                    erreichbar[ziel] = client.get(ziel).status_code in ERREICHBAR
                if not erreichbar[ziel]:
                    fehlt.append(f"{rolle}/{name}: Link nicht erreichbar {ziel}")
    return fehlt, gesehen


def gezeigt(gesehen: Aktionen) -> set[tuple[str, str]]:
    """(Methode, Adresse) aller gesehenen Aktionen, für ``erwartet <= gezeigt(gesehen)``."""
    return {(methode, adresse) for methode, adresse, _ in gesehen}
