# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fehler eines Befehls nach RFC 9457 („Problem Details for HTTP APIs“).

Beide Wege liefern dasselbe Problem: ``InProcessClient`` als ``CommandError.problem``, der HTTP-Weg
als ``application/problem+json``; ``HttpClient`` macht daraus wieder ein ``CommandError``. Das Problem
selbst ist der gemeinsame Baustein aller Schnittstellen (``apps.common.api.problems``). Meldungen
sind feste Texte oder stammen vom Eigentümer, nie aus einer Ausnahme; Validierungsfehler nennen nur
Stelle und Regel, nie Werte (``hub.contracts.validation``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

# Das Problem selbst ist ein Baustein der Plattform, gemeinsam für alle Schnittstellen.
from apps.common.api.problems import PROBLEM_TYPE_BASE, RETRYABLE_STATUS, TITLES, Problem

__all__ = [
    "CONTRACT_VIOLATED",
    "PROBLEM_TYPE_BASE",
    "RETRYABLE_STATUS",
    "TITLES",
    "RULE_KIND",
    "VALIDATION_KIND",
    "CommandError",
    "Problem",
    "json_pointer",
    "validation_problem",
]

#: Art eines Problems mit ungültigem Inhalt (422)
VALIDATION_KIND: Final = "validierung"
#: Art eines Problems, wenn der Inhalt eine fachliche Regel verletzt (422, ``CommandError.rule``)
RULE_KIND: Final = "unzulaessig"
#: Meldung, wenn der Inhalt nicht zum Vertrag passt (die Verstöße stehen unter ``errors``)
CONTRACT_VIOLATED: Final = "Der Befehl entspricht nicht seinem Vertrag."

_PATH_PART = re.compile(r"\.([^.\[]+)|\[(\d+)\]")


class CommandError(Exception):
    """Ein Befehl ist gescheitert; ``problem`` beschreibt den Grund nach RFC 9457."""

    def __init__(self, problem: Problem) -> None:
        self.problem = problem
        super().__init__(f"{problem.status} {problem.kind}")

    @classmethod
    def of(cls, status: int, kind: str, detail: str, **extensions: Any) -> CommandError:
        return cls(Problem(status=status, kind=kind, detail=detail, extensions=extensions))

    @classmethod
    def invalid(cls, detail: str, fields: Mapping[str, str]) -> CommandError:
        """
        422 (``validierung``) mit einem Fehler je Feld, etwa für Prüfungen, die der Vertrag nicht ausdrücken kann.

        ``fields`` nennt Feld (``title``) oder JSON-Pointer (``/submitter/name``) und eine feste Meldung ohne Werte;
        die Oberfläche zeigt sie am Feld des Formulars (``hub.commands.oberflaeche.Ergebnis``).
        """
        errors = tuple(
            {"pointer": field if field.startswith("/") else f"/{_escape(field)}", "detail": text}
            for field, text in fields.items()
        )
        return cls(Problem(status=422, kind=VALIDATION_KIND, detail=detail, errors=errors))

    @classmethod
    def rule(cls, detail: str, field: str | None = None) -> CommandError:
        """
        422 (``unzulaessig``), wenn der Inhalt eine fachliche Regel verletzt (Zeitraum, Überschneidung, Landesrecht).

        ``detail`` ist ein ganzer Satz, den die Oberfläche unverändert zeigt (``Ergebnis.meldung``); anders als bei
        :meth:`invalid` setzt sie ihn nicht aus Feld und Text zusammen. ``field`` nennt Anwendungen das Feld.
        """
        errors = (
            ({"pointer": field if field.startswith("/") else f"/{_escape(field)}", "detail": detail},) if field else ()
        )
        return cls(Problem(status=422, kind=RULE_KIND, detail=detail, errors=errors))

    @classmethod
    def rules(cls, violations: Sequence[tuple[str, str]]) -> CommandError:
        """
        422 (``unzulaessig``) mit mehreren Regelverstößen auf einmal, je ``(feld, satz)``, etwa Öffentlichkeit und
        Sitzungsformat einer Sitzung. ``detail`` reiht die Sätze ohne Doppelungen aneinander; die Oberfläche zeigt
        jeden Satz an seinem Feld (``Ergebnis.in_formular``). Ein leeres Feld steht für den ganzen Inhalt.
        """
        detail = " ".join(dict.fromkeys(text for _field, text in violations))
        errors = tuple(
            {"pointer": "" if not field else field if field.startswith("/") else f"/{_escape(field)}", "detail": text}
            for field, text in violations
        )
        return cls(Problem(status=422, kind=RULE_KIND, detail=detail, errors=errors))


def validation_problem(problems: Sequence[str]) -> Problem:
    """422 aus den Verstößen der Vertragsprüfung (``$.pfad: regel``); ``errors`` mit JSON-Pointer."""
    return Problem(
        status=422,
        kind=VALIDATION_KIND,
        detail=CONTRACT_VIOLATED,
        errors=tuple(_error(problem) for problem in problems),
    )


def _error(problem: str) -> dict[str, str]:
    path, _, rule = problem.partition(": ")
    return {"pointer": json_pointer(path), "detail": rule}


def json_pointer(path: str) -> str:
    """JSON-Pfad der Vertragsprüfung (``$.a[0].b``) als JSON-Pointer (``/a/0/b``, RFC 6901)."""
    if not path.startswith("$"):
        return ""
    return "".join(f"/{_escape(name or index)}" for name, index in _parts(path[1:]))


def _parts(rest: str) -> Iterable[tuple[str, str]]:
    return ((match.group(1) or "", match.group(2) or "") for match in _PATH_PART.finditer(rest))


def _escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")
