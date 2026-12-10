# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``purge_deleted`` lässt Rücknahmen aus Datenschutzgründen als Markierung stehen.

Der Abgleich mit der Quelle hebt diese Markierung nicht auf (``keeps_withdrawal`` im Ingestor). Fehlt die Zeile,
legt der nächste Abgleich das Objekt mit derselben Kennung und allen Angaben neu an, solange die Quelle es liefert.
Die Markierung ist deshalb die Sperre; erst ``--auch-datenschutz`` löscht sie.
"""

from __future__ import annotations

from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command

from insight_core.models import REASON_PRIVACY, OParlBody, OParlPerson, OParlSource

pytestmark = pytest.mark.django_db

RIS = "https://ris.fremd.example/oparl"


@pytest.fixture
def personen() -> dict[str, Any]:
    source = OParlSource.objects.create(name="Fremd-RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/body/1", source=source, name="Beispielstadt", slug="beispiel")
    gesperrt = OParlPerson.objects.create(external_id=f"{RIS}/person/1", body=body, name="Anna Beispielperson")
    gesperrt.mark_deleted(reason=REASON_PRIVACY)
    geloescht = OParlPerson.objects.create(external_id=f"{RIS}/person/2", body=body, name="Bert Beispiel")
    geloescht.mark_deleted()
    return {"gesperrt": gesperrt, "geloescht": geloescht}


@pytest.mark.parametrize("auswahl", ["body", "ids"])
def test_ruecknahme_aus_datenschutzgruenden_bleibt_als_sperre(personen: dict[str, Any], auswahl: str) -> None:
    gesperrt, geloescht = personen["gesperrt"], personen["geloescht"]
    argumente = ["--body", "beispiel"] if auswahl == "body" else ["--ids", str(gesperrt.pk), str(geloescht.pk)]
    ausgabe = StringIO()

    call_command("purge_deleted", *argumente, "--yes", stdout=ausgabe)

    gesperrt.refresh_from_db()
    assert gesperrt.deleted and gesperrt.deletion_reason == REASON_PRIVACY
    assert not OParlPerson.objects.filter(pk=geloescht.pk).exists()
    assert "bleiben als Markierung stehen" in ausgabe.getvalue()


def test_auch_datenschutz_loescht_die_ruecknahme(personen: dict[str, Any]) -> None:
    gesperrt = personen["gesperrt"]

    call_command("purge_deleted", "--ids", str(gesperrt.pk), "--auch-datenschutz", "--yes", stdout=StringIO())

    assert not OParlPerson.objects.filter(pk=gesperrt.pk).exists()
