# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gibt es eine neuere Version von mandari? (Issue #1949)

``update.sh --auto`` fragt das jede Nacht über ``manage.py neue_version`` und spielt neue Patch-Versionen selbst ein;
``manage.py doctor`` zeigt den Stand. Regeln (docs/RELEASE_POLITIK.md):

- **Patch-Versionen** derselben Linie (0.16.1 → 0.16.3) enthalten nur Korrekturen und kommen ohne Freigabe.
- **Neue Linien** (0.17.0) bringen Funktionen und Migrationen: Sie werden gemeldet und nur mit ``AUTO_UPDATE=alle``
  eingespielt. Eine neue Hauptversion wird immer nur gemeldet.

Gefragt wird die öffentliche Liste der Releases bei GitHub, ohne Angaben zur Installation. Ohne ``AUTO_UPDATE`` fragt
niemand.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final, NamedTuple

import httpx
from django.conf import settings

RELEASES: Final = "https://api.github.com/repos/mandariOSS/mandari/releases?per_page=100"
#: Werte von ``AUTO_UPDATE``; alles andere gilt als abgeschaltet
PATCH: Final = "patch"
ALLE: Final = "alle"

_TAG: Final = re.compile(r"v(\d{1,4})\.(\d{1,4})\.(\d{1,4})")
#: Abschnitt „Sicherheit“ in den Hinweisen eines Releases (docs/RELEASE_POLITIK.md, Abschnitt 7)
_SICHERHEIT: Final = re.compile(r"^#{2,4}\s+Sicherheit\b", re.MULTILINE)


class NichtAbrufbar(Exception):  # noqa: N818 - deutscher Fachbegriff
    """Die Liste der Releases ließ sich nicht lesen; der Text nennt nur die Art des Fehlers."""


class Version(NamedTuple):
    haupt: int
    neben: int
    patch: int

    def __str__(self) -> str:
        return f"v{self.haupt}.{self.neben}.{self.patch}"

    @property
    def linie(self) -> tuple[int, int]:
        return self.haupt, self.neben


@dataclass(frozen=True)
class Stand:
    laufend: Version
    #: jüngste Patch-Version der laufenden Linie, falls neuer
    patch: Version | None = None
    #: jüngste Version einer neueren Linie
    neue_linie: Version | None = None
    #: Eine Version der neueren Linien nennt Sicherheitskorrekturen
    sicherheit: bool = False

    def ziel(self, modus: str) -> Version | None:
        """Was ``update.sh --auto`` ohne Freigabe einspielt."""
        if modus == ALLE and self.neue_linie and self.neue_linie.haupt == self.laufend.haupt:
            return self.neue_linie
        return self.patch if modus in (PATCH, ALLE) else None


def lies_tag(tag: str) -> Version | None:
    """``v0.16.3`` → Version; Vorabversionen und andere Tags → ``None``."""
    treffer = _TAG.fullmatch(tag)
    return Version(*map(int, treffer.groups())) if treffer else None


def laufende_version() -> Version:
    """Version des laufenden Images aus ``pyproject.toml`` (dieselbe Zahl wie der Release-Tag, CI-geprüft)."""
    daten = tomllib.loads((settings.BASE_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    version = lies_tag(f"v{daten['project']['version']}")
    if version is None:
        raise ValueError("pyproject.toml nennt keine Version der Form 0.16.0")
    return version


def auswerten(laufend: Version, releases: Iterable[Mapping[str, Any]]) -> Stand:
    neuer: dict[Version, str] = {}
    for release in releases:
        version = lies_tag(str(release.get("tag_name", "")))
        if version and version > laufend and not release.get("draft") and not release.get("prerelease"):
            neuer[version] = str(release.get("body") or "")
    patch = max((v for v in neuer if v.linie == laufend.linie), default=None)
    neue_linie = max((v for v in neuer if v.linie > laufend.linie), default=None)
    return Stand(
        laufend,
        patch,
        neue_linie,
        sicherheit=any(_SICHERHEIT.search(text) for v, text in neuer.items() if v.linie > laufend.linie),
    )


def releases_abrufen(zeitgrenze: float = 20.0) -> list[dict[str, Any]]:
    try:
        antwort = httpx.get(
            RELEASES,
            timeout=zeitgrenze,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "mandari"},
        )
        antwort.raise_for_status()
        daten = antwort.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise NichtAbrufbar(type(exc).__name__) from exc
    if not isinstance(daten, list):
        raise NichtAbrufbar("unerwartete Antwort")
    return [eintrag for eintrag in daten if isinstance(eintrag, dict)]


def stand(zeitgrenze: float = 20.0) -> Stand:
    return auswerten(laufende_version(), releases_abrufen(zeitgrenze))
