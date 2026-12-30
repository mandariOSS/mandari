# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Der Gesamtexport ist vollständig (Issue #1795): jedes Modell mit Weg zum Mandanten, jedes Feld mit seinem Inhalt.

Fehlt etwas, dann mit Grund in ``hub/export/regeln.py``. Diese Tests schlagen fehl, sobald ein neues Modell oder Feld
dazukommt, zu dem dort eine Entscheidung nötig ist.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterator
from typing import Any

import jsonschema
import pytest
from django.apps import apps
from django.db import models
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.session.models import SessionTenant
from hub.export import abbildung, regeln
from hub.export.lauf import Lauf
from hub.export.tests.befuellen import Fueller, ohne_pruefregeln
from hub.export.verzeichnis import feldgrund, mandantenmodelle, modelle, weg_zum_mandanten

#: Fabriken ohne Typangaben
neue_organisation: Any = OrganizationFactory
#: Namensteile, die ein Geheimnis vermuten lassen
GEHEIMNISARTIG = re.compile(
    r"token|secret|password|passwort|schluessel|(^|_)key(_|$)|hash|digest|nonce|geheim|prufwert"
)


def _alle() -> list[Any]:
    return [*modelle(regeln.ORGANISATION), *modelle(regeln.MANDANT)]


def test_jedes_modell_ist_erfasst_oder_mit_grund_ausgenommen() -> None:
    erfasst = {modell.label for modell in _alle()}
    ohne = [
        klasse._meta.label
        for klasse in mandantenmodelle()
        if klasse._meta.label not in erfasst and klasse._meta.label not in regeln.AUSGENOMMEN
    ]
    assert not ohne, (
        f"Ohne Weg zum Mandanten: {ohne}. In hub/export/regeln.py unter WEGE eintragen oder mit Grund AUSGENOMMEN."
    )


def test_geheimnisartige_felder_sind_entschieden() -> None:
    offen = [
        name
        for modell in _alle()
        for feld in modell.felder()
        if not feld.is_relation
        and GEHEIMNISARTIG.search(feld.name)
        and (name := f"{modell.label}.{feld.name}") not in regeln.KEIN_GEHEIMNIS
    ]
    assert not offen, (
        f"Klingt nach einem Geheimnis: {offen}. In hub/export/regeln.py unter FELDER_AUSGENOMMEN (mit Grund) oder "
        "KEIN_GEHEIMNIS eintragen."
    )


def test_eintraege_passen_noch_zu_den_modellen() -> None:
    alle = {klasse._meta.label: klasse for klasse in mandantenmodelle()}
    assert sorted(set(regeln.AUSGENOMMEN) - set(alle)) == []
    assert sorted((set(regeln.PERSOENLICH) | set(regeln.WEGE)) - set(alle)) == []
    felder = {f"{label}.{feld.name}" for label, klasse in alle.items() for feld in klasse._meta.concrete_fields}
    assert sorted((set(regeln.FELDER_AUSGENOMMEN) | set(regeln.KEIN_GEHEIMNIS) | set(regeln.FELDNAMEN)) - felder) == []
    assert not set(regeln.FELDER_AUSGENOMMEN) & regeln.KEIN_GEHEIMNIS


def test_feldnamen_im_export_sind_eindeutig() -> None:
    for modell in _alle():
        namen = [abbildung.schluessel(feld) for feld in modell.felder()]
        assert len(namen) == len(set(namen)), f"{modell.label}: zwei Felder mit demselben Namen (regeln.FELDNAMEN)"
        assert not {"type", "withheld"} & set(namen), modell.label


def test_jeder_weg_fuehrt_ueber_pflichtverweise() -> None:
    for klasse in mandantenmodelle():
        weg = weg_zum_mandanten(klasse)
        if weg is None or klasse._meta.label in regeln.WEGE:
            continue
        aktuell: Any = klasse
        for teil in filter(None, weg[1].split("__")):
            feld = aktuell._meta.get_field(teil)
            assert not feld.null, f"{klasse._meta.label}: {weg[1]} führt über ein leeres Feld"
            aktuell = feld.related_model


# --- Inhalt ---------------------------------------------------------------------------------------------------------


@pytest.fixture
def ausgesetzt(db: None) -> Iterator[None]:
    with ohne_pruefregeln():
        yield


@pytest.fixture
def organisation(ausgesetzt: None, settings: Any, tmp_path: Any) -> Any:
    settings.MEDIA_ROOT = str(tmp_path)
    return neue_organisation(name="Fraktion Überall", slug="ueberall")


@pytest.fixture
def mandant(ausgesetzt: None, settings: Any, tmp_path: Any) -> Any:
    settings.MEDIA_ROOT = str(tmp_path)
    return SessionTenant.objects.create(name="Stadt Überall", slug="ueberall")


def _exportieren(mandant: Any) -> tuple[Lauf, zipfile.ZipFile, str]:
    lauf = Lauf(mandant, timezone.now(), mandant.name)
    archiv = zipfile.ZipFile(io.BytesIO(b"".join(lauf.paketdaten())))
    assert archiv.testzip() is None
    return lauf, archiv, archiv.namelist()[0].split("/")[0]


def _oeffentlich(klasse: type[Any]) -> dict[str, Any]:
    """Vorgaben, damit der Datensatz nicht persönlich und seine Datei nicht gelöscht ist."""
    felder = {feld.name: feld for feld in klasse._meta.concrete_fields}
    vorgaben: dict[str, Any] = {}
    if "organization" in dict(felder["visibility"].flatchoices if "visibility" in felder else ()):
        vorgaben["visibility"] = "organization"
    if "is_shared" in felder:
        vorgaben["is_shared"] = True
    if "purged_at" in felder:
        vorgaben["purged_at"] = None
    return vorgaben


@pytest.mark.django_db
@pytest.mark.parametrize("wurzel", [regeln.ORGANISATION, regeln.MANDANT])
def test_jedes_feld_jedes_modells_steht_im_export(wurzel: str, request: pytest.FixtureRequest) -> None:
    ziel = request.getfixturevalue("organisation" if wurzel == regeln.ORGANISATION else "mandant")
    fueller = Fueller(ziel)
    for modell in modelle(wurzel):
        fueller.fuellen(modell.klasse, **_oeffentlich(modell.klasse))
    lauf, archiv, ordner = _exportieren(ziel)
    assert lauf.fehler == []

    fehlend = []
    for modell in modelle(wurzel):
        zeilen = json.loads(archiv.read(f"{ordner}/data/{modell.ordner}/{modell.klasse.__name__}.json"))
        kennung = str(fueller.angelegt[modell.klasse].pk)
        zeile = next((zeile for zeile in zeilen if str(zeile["id"]) == kennung), None)
        assert zeile is not None, modell.label
        schema = json.loads(archiv.read(f"{ordner}/schema/{modell.ordner}/{modell.klasse.__name__}.schema.json"))
        jsonschema.validate(zeile, schema, cls=jsonschema.Draft202012Validator)
        if zeile.get("withheld"):
            assert "Märke" not in json.dumps(zeile, ensure_ascii=False), modell.label
            continue
        for feld in modell.felder():
            name = abbildung.schluessel(feld)
            assert name in zeile, f"{modell.label}.{feld.name}"
            marke = fueller.marken.get((modell.label, feld.name))
            if marke is None:
                continue
            wert = zeile[name]
            if isinstance(feld, models.FileField):
                wert = archiv.read(f"{ordner}/{wert}").decode()
            if marke not in json.dumps(wert, ensure_ascii=False):
                fehlend.append(f"{modell.label}.{feld.name}: {wert!r}")
    assert not fehlend

    # Kein Geheimnis: Was ausgenommen ist, steht nirgends im Paket (die PDF-Dateien sind kein lesbarer Text)
    alles = b"".join(archiv.read(name) for name in archiv.namelist()).decode(errors="replace")
    for (label, feldname), marke in fueller.marken.items():
        klasse = apps.get_model(label)
        if feldgrund(klasse._meta.get_field(feldname)) and len(marke) > 12:
            assert marke not in alles, f"{label}.{feldname} steht im Export"
