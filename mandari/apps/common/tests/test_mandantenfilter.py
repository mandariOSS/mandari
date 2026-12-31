# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zugriffe per Kennung nennen immer die Organisation (Issue #1883), dazu Tests der Abfrageschicht ``mandanten.py``.

Die Prüfregel liest Ansichten, Schnittstellen, Befehle, Abfragen und Echtzeit-Consumer am Syntaxbaum. Ein Fund ist eine
Abfrage auf ein Modell mit Organisationsbezug, die nur über die Kennung sucht::

    Motion.objects.get(pk=self.kwargs["motion_id"])

In Ordnung ist sie, wenn

- sie über ``fuer_organisation`` oder ``hole_oder_404`` beginnt,
- sie die Organisation oder ein Objekt nennt, das zu einer gehört (``meeting=meeting``, ``tenant=self.tenant``),
- die Kennung von einem geladenen Objekt stammt (``pk=motion.pk``), aus einer anderen Abfrage oder aus der Quittung eines
  Befehls, der in der Organisation lief,
- ein Kommentar ``# mandant: <Grund>`` an der Anweisung oder direkt darüber sagt, warum es ohne geht.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.http import Http404

from apps.common.mandanten import fuer_organisation, hole_oder_404, ist_mandant, mandantenmodelle, mandantenpfad
from apps.session.models import (
    SessionAgendaItem,
    SessionMeeting,
    SessionOrganization,
    SessionProtocolCorrection,
    SessionTenant,
)
from apps.tenants.models import Organization
from apps.work.motions.models import Motion, MotionComment
from apps.work.tasks.models import TaskShare

WURZEL: Final = Path(settings.BASE_DIR)
#: Dateien, die Anfragen beantworten (Teil des Pfads ab ``mandari/``)
GEPRUEFT: Final = re.compile(
    r"^(apps|insight_core)/(?!.*(^|/)(tests|migrations|management|demodaten)/)"
    r"(.*/)?((views|api|befehle)/.*|(views\w*|api|consumers|befehle|abfragen\w*|echtzeit)\.py)$"
)
KENNUNG: Final = {"pk", "id", "pk__in", "id__in"}
MANAGER: Final = {"objects", "_default_manager", "_base_manager"}
HOLEN: Final = {"get_object_or_404", "aget_object_or_404", "get_list_or_404", "hole"}
#: Methoden, die eine Abfrage zurückgeben; alles andere (``first``, ``get``) liefert ein Objekt oder einen Wert
ABFRAGE: Final = {
    "all",
    "annotate",
    "defer",
    "distinct",
    "exclude",
    "filter",
    "only",
    "order_by",
    "prefetch_related",
    "select_for_update",
    "select_related",
}
MARKE: Final = re.compile(r"#\s*mandant:\s*\S.{9,}")
#: So heißen Angaben aus der Anfrage oder aus einem Befehl; ihre Felder sind keine geladenen Objekte
EINGABEN: Final = {"payload", "body", "data", "daten", "eingabe", "inhalt", "form", "query", "params"}
Zuweisungen = dict[str, list[ast.expr]]


@dataclass
class _Abfrage:
    """Abfrage auf ein Modell mit Mandanten: Bedingungen als Schlüsselwörter und als Ausdrücke (``Q``)."""

    modell: str
    bedingungen: list[ast.keyword]
    ausdruecke: list[ast.expr]
    #: Beginnt bei einer Methode des Modells, die selbst eingrenzt (``DocumentFolder.visible_to``)
    eingegrenzt: bool


def _bezuege() -> dict[str, set[str]]:
    """Modellname → Felder, die auf eine Organisation, auf etwas aus einer Organisation oder auf ein Konto zeigen."""
    im_mandanten = set(mandantenmodelle()) | {m for m in apps.get_models() if ist_mandant(m)}
    ziele = im_mandanten | {apps.get_model(settings.AUTH_USER_MODEL)}
    return {
        modell.__name__: {
            name
            for feld in modell._meta.get_fields()
            if getattr(feld, "related_model", None) in ziele
            for name in (feld.name, getattr(feld, "attname", feld.name))
        }
        for modell in im_mandanten
        if not ist_mandant(modell)
    }


class _Pruefung:
    """Funde in einer Datei."""

    def __init__(self, quelltext: str, bezuege: dict[str, set[str]]) -> None:
        self.zeilen = quelltext.splitlines()
        self.bezuege = bezuege
        self.baum = ast.parse(quelltext)

    def funde(self) -> Iterator[tuple[int, str]]:
        yield from self._bereich(self.baum, {})

    def _bereich(self, knoten: ast.AST, zuweisungen: dict[str, list[ast.expr]]) -> Iterator[tuple[int, str]]:
        """Anweisungen einer Funktion (oder des Moduls) mit ihren Zuweisungen; innere Funktionen erben sie."""
        zuweisungen = {name: list(werte) for name, werte in zuweisungen.items()}
        eigene = list(self._eigene(knoten))
        for kind in eigene:
            if isinstance(kind, ast.Assign):
                for ziel in kind.targets:
                    if isinstance(ziel, ast.Name):
                        zuweisungen.setdefault(ziel.id, []).append(kind.value)
            elif isinstance(kind, ast.AnnAssign | ast.NamedExpr) and isinstance(kind.target, ast.Name) and kind.value:
                zuweisungen.setdefault(kind.target.id, []).append(kind.value)
        erledigt: set[int] = set()
        for kind in eigene:
            if isinstance(kind, ast.Call) and id(kind) not in erledigt:
                kette = self._kette(kind, zuweisungen)
                if kette is None:
                    continue
                # Die inneren Aufrufe der Kette gehören dazu
                innen: ast.AST = kind
                while isinstance(innen, ast.Call | ast.Attribute):
                    erledigt.add(id(innen))
                    innen = innen.func if isinstance(innen, ast.Call) else innen.value
                if kind.args:
                    erledigt.add(id(kind.args[0]))
                if self._ohne_mandant(kette, zuweisungen) and not self._markiert(kind):
                    yield kind.lineno, ast.unparse(kind)[:160]
        for kind in ast.walk(knoten):
            if isinstance(kind, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) and kind in eigene:
                yield from self._bereich(kind, zuweisungen)

    def _eigene(self, knoten: ast.AST) -> Iterator[ast.AST]:
        """Knoten ohne den Inhalt innerer Funktionen (die Funktionen selbst schon), äußere Aufrufe zuerst."""
        for kind in ast.iter_child_nodes(knoten):
            yield kind
            if not isinstance(kind, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                yield from self._eigene(kind)

    def _kette(self, aufruf: ast.Call, zuweisungen: Zuweisungen, tiefe: int = 0) -> _Abfrage | None:
        bedingungen: list[ast.keyword] = []
        ausdruecke: list[ast.expr] = []
        eingegrenzt = False
        name = aufruf.func.attr if isinstance(aufruf.func, ast.Attribute) else getattr(aufruf.func, "id", "")
        knoten: ast.expr = aufruf
        if name in HOLEN and aufruf.args:
            # Ohne eigenen Bezug filtert ``Kontext.hole`` selbst nach dem Mandanten
            if name == "hole" and all(k.arg in {"meldung", "sperren"} for k in aufruf.keywords):
                return None
            bedingungen += aufruf.keywords
            knoten = aufruf.args[0]
            if name == "hole":
                bedingungen.append(ast.keyword("pk", aufruf.args[1] if len(aufruf.args) > 1 else ast.Constant(None)))
        while True:
            if isinstance(knoten, ast.Call) and isinstance(knoten.func, ast.Attribute):
                if knoten.func.attr in {"filter", "get", "aget"}:
                    bedingungen += knoten.keywords
                    ausdruecke += knoten.args
                elif isinstance(knoten.func.value, ast.Name) and knoten.func.value.id in self.bezuege:
                    # ``DocumentFolder.visible_to(organization, membership)``: grenzt selbst ein
                    eingegrenzt = eingegrenzt or bool(knoten.args)
                knoten = knoten.func.value
            elif isinstance(knoten, ast.Attribute):
                if knoten.attr in MANAGER:
                    modell = knoten.value
                    break
                knoten = knoten.value
            elif isinstance(knoten, ast.Name) and knoten.id in self.bezuege:
                modell = knoten
                break
            elif isinstance(knoten, ast.Name) and tiefe == 0 and len(werte := zuweisungen.get(knoten.id, [])) == 1:
                # ``menge = Modell.objects.select_related(…)`` und danach ``menge.get(pk=…)``
                wert = werte[0]
                if not (isinstance(wert, ast.Call) and getattr(wert.func, "attr", "") in ABFRAGE):
                    return None
                vorher = self._kette(wert, zuweisungen, tiefe + 1)
                if vorher is not None:
                    vorher.bedingungen += bedingungen
                    vorher.ausdruecke += ausdruecke
                return vorher
            else:
                return None
        modellname = modell.attr if isinstance(modell, ast.Attribute) else getattr(modell, "id", "")
        return _Abfrage(modellname, bedingungen, ausdruecke, eingegrenzt) if modellname in self.bezuege else None

    def _ohne_mandant(self, abfrage: _Abfrage, zuweisungen: Zuweisungen) -> bool:
        if abfrage.eingegrenzt or any(b.arg is None for b in abfrage.bedingungen):
            return False
        kennungen = [b.value for b in abfrage.bedingungen if b.arg in KENNUNG]
        bindet = any(self._bindet(abfrage.modell, b) for b in abfrage.bedingungen)
        for ausdruck in abfrage.ausdruecke:
            auch, weitere = self._q(abfrage.modell, ausdruck, zuweisungen)
            bindet = bindet or auch
            kennungen += weitere
        return not bindet and not all(self._bekannt(wert, zuweisungen) for wert in kennungen)

    def _bindet(self, modell: str, bedingung: ast.keyword) -> bool:
        """
        Nennt die Bedingung eine Organisation oder ein Objekt aus ihr? Ein fester Wert tut das nie:
        ``organization__isnull=False`` und ``meeting__status="draft"`` gelten für jede Organisation.
        """
        if not bedingung.arg or isinstance(bedingung.value, ast.Constant) or bedingung.arg.endswith("__isnull"):
            return False
        return bedingung.arg.split("__")[0] in self.bezuege[modell]

    def _q(
        self, modell: str, ausdruck: ast.expr, zuweisungen: Zuweisungen, tiefe: int = 0
    ) -> tuple[bool, list[ast.expr]]:
        """Bindet ein ``Q``-Ausdruck an die Organisation, und welche Kennungen nennt er? Bei „oder“ auf beiden Seiten."""
        if isinstance(ausdruck, ast.BinOp):
            (links, a), (rechts, b) = (
                self._q(modell, seite, zuweisungen, tiefe) for seite in (ausdruck.left, ausdruck.right)
            )
            return (links and rechts if isinstance(ausdruck.op, ast.BitOr) else links or rechts), a + b
        if isinstance(ausdruck, ast.Call) and getattr(ausdruck.func, "id", "") == "Q":
            teile = [self._q(modell, wert, zuweisungen, tiefe) for wert in ausdruck.args]
            return (
                any(self._bindet(modell, b) for b in ausdruck.keywords) or any(bindet for bindet, _ in teile),
                [b.value for b in ausdruck.keywords if b.arg in KENNUNG] + [k for _, weitere in teile for k in weitere],
            )
        if isinstance(ausdruck, ast.Name) and tiefe < 3 and (werte := zuweisungen.get(ausdruck.id)):
            teile = [self._q(modell, wert, zuweisungen, tiefe + 1) for wert in werte]
            return all(bindet for bindet, _ in teile), [k for _, weitere in teile for k in weitere]
        return False, []

    def _bekannt(self, wert: ast.expr, zuweisungen: Zuweisungen, tiefe: int = 0) -> bool:
        """Stammt die Kennung aus einem geladenen Objekt, einer anderen Abfrage oder der Quittung eines Befehls?"""
        text = ast.unparse(wert)
        if ".quittung." in text or any(f".{manager}." in text for manager in MANAGER):
            return True
        if isinstance(wert, ast.Call) and getattr(wert.func, "attr", "") in {"values", "values_list"}:
            return True
        if isinstance(wert, ast.Attribute):
            traeger = wert.value
            if isinstance(traeger, ast.Name):
                quellen = [ast.unparse(w) for w in zuweisungen.get(traeger.id, [])]
                if traeger.id == "self" or traeger.id in EINGABEN or any(map(self._angaben, quellen)):
                    return False
            return wert.attr in {"pk", "id"} or wert.attr.endswith("_id")
        if isinstance(wert, ast.ListComp | ast.SetComp | ast.GeneratorExp):
            return self._bekannt(wert.elt, zuweisungen, tiefe)
        if isinstance(wert, ast.Name) and tiefe < 3 and wert.id in zuweisungen:
            return all(self._bekannt(w, zuweisungen, tiefe + 1) for w in zuweisungen[wert.id])
        return False

    @staticmethod
    def _angaben(quelle: str) -> bool:
        """Nimmt eine Zuweisung Angaben aus der Anfrage, ohne ein Objekt zu laden?"""
        roh = re.search(r"\brequest\.(GET|POST|data|body)\b|\bkwargs\b|\bpayload\b", quelle) is not None
        return (
            roh
            and not any(f".{manager}" in quelle for manager in MANAGER)
            and not any(f"{name}(" in quelle for name in (*HOLEN, "fuer_organisation", "filter", "get_object"))
        )

    def _markiert(self, aufruf: ast.Call) -> bool:
        """``# mandant: …`` in den Zeilen des Aufrufs oder im Kommentar direkt über der Anweisung."""
        anfang = aufruf.lineno - 1
        while anfang > 0 and self.zeilen[anfang - 1].rstrip().endswith(("(", "[", "{", "=", ",")):
            anfang -= 1
        while anfang > 0 and self.zeilen[anfang - 1].lstrip().startswith("#"):
            anfang -= 1
        return any(MARKE.search(zeile) for zeile in self.zeilen[anfang : aufruf.end_lineno])


def _dateien() -> list[str]:
    pfade = (p.relative_to(WURZEL).as_posix() for b in ("apps", "insight_core") for p in (WURZEL / b).rglob("*.py"))
    return sorted(p for p in pfade if GEPRUEFT.match(p))


def test_kein_zugriff_per_kennung_ohne_organisation() -> None:
    bezuege = _bezuege()
    dateien = _dateien()
    assert len(dateien) > 150, "Das Muster GEPRUEFT findet die Ansichten nicht mehr"
    funde = [
        f"{datei}:{zeile}: {text}"
        for datei in dateien
        for zeile, text in _Pruefung((WURZEL / datei).read_text("utf-8"), bezuege).funde()
    ]
    assert not funde, (
        "Zugriff per Kennung ohne Organisation (fuer_organisation, hole_oder_404 oder „# mandant: <Grund>“, "
        "docs/MANDANTENTRENNUNG.md):\n" + "\n".join(funde)
    )


@pytest.mark.parametrize(
    ("zeilen", "fund"),
    [
        ('Motion.objects.get(pk=self.kwargs["x"])', True),
        ('Motion.objects.select_related("author").filter(pk=kennung).first()', True),
        ('get_object_or_404(Motion, pk=kwargs["x"])', True),
        ('menge = Motion.objects.select_related("author")\nmenge.get(id=kennung)', True),
        ('Motion.objects.filter(pk=kennung, status="draft")', True),
        ("Motion.objects.exclude(organization=org).get(pk=kennung)", True),
        ("kontext.hole(Motion, kennung, meldung='', status='draft')", True),
        ("Motion.objects.filter(pk=kennung)  # mandant: kurz", True),
        ('Motion.objects.filter(Q(status="draft") | Q(status="review"), pk=kennung)', True),
        ("Motion.objects.filter(Q(pk=kennung) & Q(status='draft'))", True),
        ("Motion.objects.filter(Q(organization=org) | Q(status='draft'), pk=kennung)", True),
        ("Motion.objects.filter(unbekannt(), pk=kennung)", True),
        ("Motion.objects.get(pk=kennung, organization__isnull=False)", True),
        ('eingabe = SimpleNamespace(motion_id=request.GET["id"])\nMotion.objects.get(pk=eingabe.motion_id)', True),
        ("def f(request, payload):\n    Motion.objects.get(pk=payload.motion_id)", True),
        ("Motion.objects.filter(Q(organization=org) | Q(organization__in=andere), pk=kennung)", False),
        ("eigene = Q(organization=org)\nMotion.objects.filter(eigene, pk=kennung)", False),
        ("Motion.objects.get(pk=kennung, organization=self.organization)", False),
        ("get_object_or_404(Motion.objects.filter(organization=org), pk=kennung)", False),
        ("fuer_organisation(Motion, org).get(pk=kennung)", False),
        ("get_object_or_404(DocumentFolder.visible_to(org, mitglied), id=kennung)", False),
        ("motion = Motion.objects.get(pk=andere.pk)\nmotion.comments.filter(pk=kennung)", False),
        ("kontext.hole(Motion, kennung, meldung='')", False),
        ("Motion.objects.filter(pk=motion.pk).update(status='draft')", False),
        ("Motion.objects.filter(Q(organization=org), pk=kennung)", False),
        ("Motion.objects.get(pk=ergebnis.quittung.reference)", False),
        ("neu = ergebnis.quittung.reference\nMotion.objects.get(pk=neu)", False),
        ("# mandant: Zugriff prüft access_level darunter\nMotion.objects.get(pk=kennung)", False),
        ("OParlPaper.objects.get(pk=kennung)", False),
    ],
)
def test_regel(zeilen: str, fund: bool) -> None:
    assert bool(list(_Pruefung(zeilen, _bezuege()).funde())) is fund


def test_jedes_modell_hat_hoechstens_einen_weg_zum_mandanten() -> None:
    """Zwei gleichwertige Wege meldet ``mandantenpfad`` mit ``ImproperlyConfigured``: ``mandanten_pfad`` ergänzen."""
    modelle = mandantenmodelle()
    assert len(modelle) > 150
    assert mandantenpfad(TaskShare, Organization) == "task__organization"
    assert mandantenpfad(SessionProtocolCorrection, SessionTenant) == "protocol__meeting__tenant"
    # Ein Antrag nennt die Verwaltung, bei der er liegt, nur nebenbei: Er gehört der Fraktion
    assert mandantenpfad(Motion, SessionTenant) is None


class _Mandanten:
    def __init__(self) -> None:
        self.eins, self.zwei = (Organization.objects.create(name=n, slug=n) for n in ("eins", "zwei"))
        self.motion = Motion.objects.create(organization=self.zwei, title="Antrag")
        self.kommentar = MotionComment.objects.create(motion=self.motion, content="Hinweis")


@pytest.mark.django_db
def test_fremd_und_unbekannt_sind_dasselbe() -> None:
    welt = _Mandanten()
    assert hole_oder_404(Motion, welt.zwei, welt.motion.pk) == welt.motion
    assert hole_oder_404(MotionComment.objects.select_related("motion"), welt.zwei, str(welt.kommentar.pk)).motion
    assert not fuer_organisation(MotionComment, welt.eins).exists()
    for mandant, kennung in ((welt.eins, welt.motion.pk), (welt.zwei, welt.eins.pk), (welt.zwei, "keine-kennung")):
        with pytest.raises(Http404):
            hole_oder_404(Motion, mandant, kennung)
    with pytest.raises(Http404):
        hole_oder_404(Motion, welt.zwei, welt.motion.pk, status="deleted")


@pytest.mark.django_db
def test_verwaltung_ist_auch_ein_mandant() -> None:
    eins, zwei = (SessionTenant.objects.create(name=n, slug=n) for n in ("stadt-eins", "stadt-zwei"))
    gremium = SessionOrganization.objects.create(tenant=zwei, name="Rat")
    sitzung = SessionMeeting.objects.create(tenant=zwei, organization=gremium, name="Rat", start="2030-01-01T18:00Z")
    punkt = SessionAgendaItem.objects.create(meeting=sitzung, number="1", name="Begrüßung")
    assert fuer_organisation(SessionAgendaItem, zwei).get() == punkt
    assert not fuer_organisation(SessionAgendaItem.objects.all(), eins).exists()


def test_modell_ohne_mandanten() -> None:
    ratsdaten: type[models.Model] = apps.get_model("insight_core.OParlPaper")
    with pytest.raises(ImproperlyConfigured):
        fuer_organisation(ratsdaten, Organization(name="A"))
