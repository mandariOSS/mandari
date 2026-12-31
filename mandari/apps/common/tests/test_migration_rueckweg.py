"""
Rückweg-Sperre der Verschlüsselungsmigrationen (Issue #1695): Zurück erst, wenn nichts mehr verschlüsselt ist und
jeder einzeilige Wert in seine alte Spalte passt.
"""

from __future__ import annotations

import importlib
import io
from typing import Any, cast

import pytest
from django.apps import apps as django_apps
from django.core.management import call_command
from django.db import connection, migrations
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.operations.base import Operation
from django.test import override_settings

from apps.common.feldverschluesselung import VerschluesseltesJSONFeld, VerschluesseltesTextfeld
from apps.common.migration_rueckweg import _ist_dateifeld, befunde, rueckweg_sperre
from apps.common.tests import factories
from apps.work.tasks.models import Task

pytestmark = pytest.mark.django_db

fabrik: Any = factories


def _flach(operationen: list[Operation]) -> list[Operation]:
    """Operationen samt denen in ``SeparateDatabaseAndState``."""
    alle: list[Operation] = []
    for operation in operationen:
        alle.append(operation)
        if isinstance(operation, migrations.SeparateDatabaseAndState):
            alle += _flach([*operation.database_operations, *operation.state_operations])
    return alle


def _stellt_um(operation: Operation) -> bool:
    """Legt die Operation ein verschlüsseltes Text-, JSON- oder Dateifeld an oder stellt eines um?"""
    if not isinstance(operation, migrations.AlterField | migrations.AddField):
        return False
    feld = operation.field
    return isinstance(feld, VerschluesseltesTextfeld | VerschluesseltesJSONFeld) or _ist_dateifeld(feld)


def _ist_sperre(operation: Operation) -> bool:
    return isinstance(operation, migrations.RunPython) and operation.reverse_code not in (
        None,
        migrations.RunPython.noop,
    )


def _migration(app_label: str, endung: str) -> migrations.Migration:
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    (name,) = [name for (app, name) in loader.disk_migrations if app == app_label and name.endswith(endung)]
    return loader.disk_migrations[(app_label, name)]


def test_jede_verschluesselungsmigration_sperrt_den_rueckweg() -> None:
    """
    Wer ein Feld auf Geheimtext umstellt, braucht eine Sperre **nach** der letzten Umstellung (zurück läuft sie
    zuerst): ``rueckweg_sperre`` oder ein eigenes ``RunPython`` mit Rückweg.
    """
    fehlend = []
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    for (app_label, name), migration in sorted(loader.disk_migrations.items()):
        operationen = list(migration.operations)
        umstellungen = [i for i, operation in enumerate(operationen) if any(map(_stellt_um, _flach([operation])))]
        if not umstellungen:
            continue
        if not any(_ist_sperre(operation) for operation in operationen[umstellungen[-1] + 1 :]):
            fehlend.append(f"{app_label}.{name}")
    assert fehlend == []


def test_sperre_haelt_geheimtext_auf() -> None:
    org = fabrik.OrganizationFactory()
    aufgabe = Task.objects.create(organization=org, title="Haushalt", description="Geheime Beschreibung")
    umstellung = _migration("work", "_verschluesselte_inhaltsfelder").operations
    assert _ist_sperre(umstellung[-1])
    # Beim echten Rückweg liefert Django die damaligen Modelle; hier fehlen inzwischen entfernte (TaskComment, #481)
    heutige = [o for o in umstellung if getattr(o, "model_name", "").lower() in django_apps.all_models["work"]]
    sperre = rueckweg_sperre("work", "0110_verschluesselte_inhaltsfelder", heutige)
    rueckweg: Any = cast(migrations.RunPython, sperre).reverse_code

    with pytest.raises(RuntimeError, match=r"Task\.description noch verschlüsselt") as fehler:
        rueckweg(django_apps, None)
    assert "Geheime" not in str(fehler.value)

    with override_settings(FELDVERSCHLUESSELUNG=False):
        call_command("inhalte_verschluesseln", "--rueckwaerts", stdout=io.StringIO())
    rueckweg(django_apps, None)
    assert Task.objects.get(pk=aufgabe.pk).description == "Geheime Beschreibung"


def test_zu_langer_einzeiliger_wert_haelt_auf() -> None:
    """Der Rückweg auf ``varchar(n)`` kürzte still; die Länge kommt aus ``max_length`` des einzeiligen Felds."""
    org = fabrik.OrganizationFactory()
    with override_settings(FELDVERSCHLUESSELUNG=False):
        Task.objects.create(organization=org, title="t", description="x" * 11)
    umstellung = migrations.AlterField(
        "task", "description", VerschluesseltesTextfeld(einzeilig=True, max_length=10, blank=True)
    )

    assert befunde("work", [umstellung], django_apps) == ["Task.description länger als 10 Zeichen"]
    mehrzeilig = migrations.AlterField("task", "description", VerschluesseltesTextfeld(max_length=10, blank=True))
    assert befunde("work", [mehrzeilig], django_apps) == []


def test_umstellung_im_modellstand_zaehlt_mit() -> None:
    """Eigener Spaltenwechsel (``SeparateDatabaseAndState``, etwa die IP-Adresse in ``work.0114``)."""
    org = fabrik.OrganizationFactory()
    Task.objects.create(organization=org, title="t", description="Geheim")
    eigener_wechsel = migrations.SeparateDatabaseAndState(
        state_operations=[migrations.AlterField("task", "description", VerschluesseltesTextfeld(blank=True))]
    )

    assert befunde("work", [eigener_wechsel], django_apps) == ["Task.description noch verschlüsselt"]


def test_klartext_json_mit_praefix_im_inhalt_haelt_nicht_auf() -> None:
    """Nur ein verschlüsselter JSON-String an der Wurzel zählt, nicht ``enc:v1:`` irgendwo in einem Klartext-Objekt."""
    from apps.common.feldverschluesselung import PRAEFIX, fuer_update
    from apps.tenants.models import Organization

    klartext = {"hinweis": f"Format {PRAEFIX} …", PRAEFIX: [PRAEFIX]}
    with override_settings(FELDVERSCHLUESSELUNG=False):
        org = fabrik.OrganizationFactory(settings=klartext)
    umstellung = migrations.AlterField("organization", "settings", VerschluesseltesJSONFeld(default=dict, blank=True))
    rueckweg = importlib.import_module("apps.tenants.migrations.0037_verschluesselte_organisationsdaten")

    assert befunde("tenants", [umstellung], django_apps) == []
    rueckweg.rueckweg_pruefen(django_apps, None)

    Organization._base_manager.filter(pk=org.pk).update(**fuer_update(org, {"settings": klartext}))
    assert befunde("tenants", [umstellung], django_apps) == ["Organization.settings noch verschlüsselt"]
    with pytest.raises(RuntimeError, match="Organization"):
        rueckweg.rueckweg_pruefen(django_apps, None)
