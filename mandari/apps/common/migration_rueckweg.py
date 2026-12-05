# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sperre für den Rückweg einer Verschlüsselungsmigration (Issue #1695).

Wer eine Migration zurücknimmt, die ein Feld auf ``VerschluesseltesTextfeld``, ``VerschluesseltesJSONFeld`` oder
``VerschluesseltesDateifeld`` umstellt, verliert ohne vorherigen Rückweg der Daten Inhalte, und zwar still:

- Ein früheres ``CharField`` (``einzeilig=True``) wird wieder ``varchar(n)``. PostgreSQL kürzt beim Typwechsel
  (``USING …::varchar(n)``) den längeren Geheimtext und zu lange Klartexte ohne Fehler.
- Bei Dateien löscht der Rückweg die Spalte ``<feld>_schluessel`` mit den Datenschlüsseln. Die Dateien im Speicher
  sind danach nicht mehr lesbar.
- Text- und JSON-Spalten behalten ihren Typ, ein älterer Programmstand zeigt aber den Geheimtext statt des Inhalts.

``rueckweg_sperre`` leitet die Prüfungen aus den Operationen der Migration ab und bricht den Rückweg ab, solange noch
Geheimtext, ein Datenschlüssel oder ein zu langer einzeiliger Wert in der Datenbank steht. Vorwärts tut sie nichts.
Sie gehört als **letzte** Operation in die Migration; zurück läuft sie damit zuerst::

    class Migration(migrations.Migration):
        operations = [migrations.AlterField(...), ...]
        operations += [rueckweg_sperre("work", __name__, operations)]
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from django.db import migrations, models
from django.db.migrations.operations.base import Operation
from django.db.models.functions import Cast, Length

from apps.common.feldverschluesselung import PRAEFIX, VerschluesseltesJSONFeld, VerschluesseltesTextfeld

#: Endung der Spalte mit dem Datenschlüssel einer Datei (``dateiverschluesselung.SCHLUESSEL_ENDUNG``)
SCHLUESSEL_ENDUNG = "_schluessel"

#: Anfang eines verschlüsselten JSON-Felds als Text gelesen: An der Wurzel steht ein JSON-String mit dem Geheimtext
JSON_PRAEFIX = '"' + PRAEFIX


def json_verschluesselt(zeilen: Any, feld: str) -> bool:
    """
    Steht in ``feld`` (JSON) noch Geheimtext? Nur der verschlüsselte Wurzelwert zählt, nicht ``enc:v1:`` irgendwo in
    einem Klartext-Objekt (das gültig ist und keinen Rückweg der Daten braucht). Auch für die eigenen Prüfungen der
    Migrationen (``session.0080``, ``session.0081``, ``tenants.0037``).
    """
    roh = zeilen.annotate(_roh=Cast(feld, output_field=models.TextField()))
    return bool(roh.filter(_roh__startswith=JSON_PRAEFIX).exists())


def _ist_dateifeld(feld: models.Field[Any, Any]) -> bool:
    """``VerschluesseltesDateifeld``, erkannt an ``schluessel_attname``, ohne dessen Modul zu importieren."""
    return isinstance(feld, models.FileField) and hasattr(type(feld), "schluessel_attname")


def _felder(operationen: Iterable[Operation]) -> list[tuple[str, str, models.Field[Any, Any]]]:
    """
    (Modell, Feld, neues Feld) der Operationen, die ein Feld anlegen oder ändern, auch im Modellstand von
    ``SeparateDatabaseAndState`` (eigener Spaltenwechsel, etwa ``inet`` → ``text`` in ``work.0114``).
    """
    felder = []
    for operation in operationen:
        if isinstance(operation, migrations.AlterField | migrations.AddField):
            felder.append((operation.model_name, operation.name, operation.field))
        elif isinstance(operation, migrations.SeparateDatabaseAndState):
            felder += _felder(operation.state_operations)
    return felder


def befunde(app_label: str, operationen: Sequence[Operation], apps: Any) -> list[str]:
    """Was dem Rückweg noch entgegensteht (Modell und Feld, keine Werte)."""
    gefunden: list[str] = []
    for modell_name, feld, neu in _felder(operationen):
        modell = apps.get_model(app_label, modell_name)
        zeilen = modell._base_manager.all()
        name = f"{modell.__name__}.{feld}"
        if isinstance(neu, VerschluesseltesTextfeld):
            if zeilen.filter(**{f"{feld}__startswith": PRAEFIX}).exists():
                gefunden.append(f"{name} noch verschlüsselt")
            if neu.einzeilig and neu.max_length is not None:
                laenge = neu.max_length
                if zeilen.annotate(_laenge=Length(feld)).filter(_laenge__gt=laenge).exists():
                    gefunden.append(f"{name} länger als {laenge} Zeichen")
        elif isinstance(neu, VerschluesseltesJSONFeld):
            if json_verschluesselt(zeilen, feld):
                gefunden.append(f"{name} noch verschlüsselt")
        elif _ist_dateifeld(neu):
            # Ein Datenschlüssel ohne Datei (Name geleert) ist wertlos und hält den Rückweg nicht auf
            mit_datei = zeilen.exclude(**{feld: ""}).exclude(**{f"{feld}__isnull": True})
            if mit_datei.filter(**{f"{feld}{SCHLUESSEL_ENDUNG}__isnull": False}).exists():
                gefunden.append(f"{name}: Dateien noch verschlüsselt")
    return gefunden


def rueckweg_sperre(app_label: str, migration: str, operationen: Sequence[Operation]) -> migrations.RunPython:
    """
    ``RunPython``, das vorwärts nichts tut und den Rückweg abbricht, solange er Inhalte verlöre. ``migration`` ist der
    Modulname der Migration (``__name__``, bleibt beim Umnummerieren richtig).
    """
    operationen = tuple(operationen)
    migration = migration.rsplit(".", 1)[-1]

    def pruefen(apps: Any, schema_editor: Any) -> None:
        gefunden = befunde(app_label, operationen, apps)
        if gefunden:
            raise RuntimeError(
                f"{app_label}.{migration} zurück: {'; '.join(gefunden)}. Erst mit FELDVERSCHLUESSELUNG=aus "
                "manage.py inhalte_verschluesseln --rueckwaerts und dateien_verschluesseln --rueckwaerts ausführen "
                "und zu lange Werte kürzen (docs/KRYPTOKONZEPT.md, Rückweg)."
            )

    return migrations.RunPython(migrations.RunPython.noop, pruefen, elidable=False)
