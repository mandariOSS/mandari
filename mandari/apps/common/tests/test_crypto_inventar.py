# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kein neues Inhaltsfeld einer Organisation im Klartext (Issue #1695).

Jedes Inhaltsfeld eines Mandantenmodells ist verschlüsselt (``crypto_registry.py``), bewusst Klartext mit
Grund (``crypto_inventar.KLARTEXT_BEGRUENDET``) oder steht in der Liste der noch offenen Felder
(``klartext_offen.json``). Die offene Liste darf nur kürzer werden: Ein neues Feld gehört nicht hinein,
sondern wird verschlüsselt angelegt. Dass sie in einem Pull Request nicht wächst, prüft zusätzlich
``scripts/check_klartext_ratchet.py`` gegenüber dem Basisstand.
"""

from __future__ import annotations

import json

from django.apps import apps

from apps.common.crypto_inventar import (
    KLARTEXT_BEGRUENDET,
    OFFEN_DATEI,
    PLATTFORMMODELLE,
    inhaltsfelder,
    noch_offen,
)
from apps.common.crypto_registry import DATEI_VERWEISE, ENCRYPTED_FIELDS, Speicherform

# Ein Dateiverweis liest über ein verschlüsseltes Dateifeld und gilt als verschlüsselt
VERSCHLUESSELT = {entry.label for entry in ENCRYPTED_FIELDS} | DATEI_VERWEISE.keys()


def test_jedes_inhaltsfeld_ist_verschluesselt_begruendet_oder_offen() -> None:
    neu = sorted(
        label
        for label, _feld in inhaltsfelder()
        if label not in VERSCHLUESSELT and label not in KLARTEXT_BEGRUENDET and label not in noch_offen()
    )
    assert not neu, (
        "Neue Inhaltsfelder einer Organisation im Klartext. Bitte verschlüsselt anlegen und in "
        "apps/common/crypto_registry.py eintragen; nur technisch zwingende Metadaten mit Grund in "
        f"apps/common/crypto_inventar.py (KLARTEXT_BEGRUENDET). Die Liste klartext_offen.json wächst nicht: {neu}"
    )


def test_offene_liste_enthaelt_nur_offene_felder() -> None:
    """Ein inzwischen verschlüsseltes, begründetes oder entferntes Feld wird aus der offenen Liste gestrichen."""
    aktuell = {label for label, _feld in inhaltsfelder()}
    veraltet = sorted(label for label in noch_offen() if label not in aktuell or label in VERSCHLUESSELT)
    assert not veraltet, f"Aus apps/common/klartext_offen.json streichen (erledigt oder entfallen): {veraltet}"
    doppelt = sorted(noch_offen() & KLARTEXT_BEGRUENDET.keys())
    assert not doppelt, f"Steht sowohl in KLARTEXT_BEGRUENDET als auch in klartext_offen.json: {doppelt}"


def test_offene_liste_ist_sortiert_und_ohne_dubletten() -> None:
    eintraege = json.loads(OFFEN_DATEI.read_text(encoding="utf-8"))
    assert eintraege == sorted(set(eintraege)), "klartext_offen.json sortiert und ohne Dubletten halten"


def test_begruendungen_passen_zu_den_modellen() -> None:
    aktuell = {label for label, _feld in inhaltsfelder()}
    veraltet = sorted(label for label in KLARTEXT_BEGRUENDET if label not in aktuell)
    assert not veraltet, f"KLARTEXT_BEGRUENDET nennt Felder, die kein Inhaltsfeld (mehr) sind: {veraltet}"
    verschluesselt = sorted(KLARTEXT_BEGRUENDET.keys() & VERSCHLUESSELT)
    assert not verschluesselt, f"Verschlüsselt und zugleich als Klartext begründet: {verschluesselt}"
    for label, grund in KLARTEXT_BEGRUENDET.items():
        assert grund.strip(), f"{label}: Grund fehlt"


def test_dateiverweise_zeigen_auf_verschluesselte_dateien() -> None:
    """Ein Verweis liest über sein Ziel: Das muss ein verschlüsseltes Dateifeld sein, der Verweis kann Altbestand erfassen."""
    dateien = {entry.label for entry in ENCRYPTED_FIELDS if entry.form is Speicherform.DATEI}
    for verweis, ziel in DATEI_VERWEISE.items():
        assert ziel in dateien, f"{verweis}: Ziel {ziel} ist kein verschlüsseltes Dateifeld"
        model, name = verweis.rsplit(".", 1)
        feld = apps.get_model(model)._meta.get_field(name)
        assert getattr(feld, "verweis_ziel", None) == ziel, f"{verweis}: Feld liest nicht über {ziel}"
        assert callable(getattr(feld, "inhalte_erfassen", None)), f"{verweis}: inhalte_erfassen fehlt"


def test_plattformmodelle_gibt_es() -> None:
    for label in PLATTFORMMODELLE:
        apps.get_model(label)  # eine entfallene Ausnahme fällt auf
