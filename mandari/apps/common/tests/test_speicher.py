# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Speicherkontingent je Organisation (Issue #2076, Grundschutz++ KONF.15.1), ``apps/common/speicher.py``.

Damit die Tests ohne große Dateien auskommen, zählt ein „GB“ hier 1.000 Byte. Den Weg über die Oberfläche prüfen
``apps/work/motions/tests/test_dokument_anhaenge.py`` und ``apps/session/tests/test_befehle_anlagen.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import transaction

from apps.common import service_levels, speicher
from apps.common.crypto_registry import ENCRYPTED_FIELDS, Speicherform
from apps.common.speicher import SpeicherVollError
from apps.common.tests import factories
from apps.session.models import SessionFileBlob, SessionTenant
from apps.work.motions.models import OrganizationLetterhead
from apps.work.support.models import SupportTicket, SupportTicketAttachment
from apps.work.tasks.models import Task, TaskAttachment

pytestmark = pytest.mark.django_db

fabrik: Any = factories


@pytest.fixture(autouse=True)
def _umgebung(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    settings.MEDIA_ROOT = str(tmp_path)
    settings.SPEICHER_WORK_GB = 2
    settings.SPEICHER_SESSION_GB = 3
    monkeypatch.setattr(speicher, "GB", 1000)
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def org() -> Any:
    return fabrik.OrganizationFactory()


def _anhang(org: Any, groesse: int) -> TaskAttachment:
    aufgabe = Task.objects.create(organization=org, title="Haushalt")
    return TaskAttachment.objects.create(task=aufgabe, file=ContentFile(b"x" * groesse, name="a.pdf"), filename="a.pdf")


def test_grenze_vorgabe_eigener_wert_und_ohne_grenze(org: Any) -> None:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    assert (speicher.grenze(org), speicher.grenze(tenant)) == (2000, 3000)
    org.speicher_gb = 7
    assert speicher.grenze(org) == 7000
    org.speicher_gb = 0
    assert speicher.grenze(org) == 0
    speicher.pruefen(org, 10**9)  # ohne Grenze passt alles


def test_gezaehlt_wird_nur_die_eigene_organisation(org: Any) -> None:
    _anhang(org, 500)
    OrganizationLetterhead.objects.create(organization=org, name="Kopf", pdf_file=ContentFile(b"y" * 300, name="k.pdf"))
    _anhang(fabrik.OrganizationFactory(), 900)
    stand = speicher.stand(org)
    # Verschlüsselte Dateien sind um den Umschlag größer
    assert 800 <= stand.belegt < 1200 and stand.grenze == 2000
    assert speicher.stand(org, neu=True).belegt == speicher.messen(org)


def test_volle_organisation_lehnt_ab_und_laesst_nichts_zurueck(org: Any, tmp_path: Path) -> None:
    _anhang(org, 1500)
    vorher = sorted(tmp_path.rglob("*.pdf"))
    with pytest.raises(SpeicherVollError, match="passt nicht mehr in den Speicher") as fehler, transaction.atomic():
        _anhang(org, 600)
    assert "von 2 KB belegt" in fehler.value.messages[0]
    assert sorted(tmp_path.rglob("*.pdf")) == vorher
    _anhang(fabrik.OrganizationFactory(), 600)  # andere Organisationen bleiben unberührt


def test_nach_dem_loeschen_ist_sofort_wieder_platz(org: Any) -> None:
    alt = _anhang(org, 1500)
    assert speicher.stand(org).knapp is False
    alt.file.storage.delete(str(alt.file.name))
    alt.delete()
    _anhang(org, 1500)  # der gemerkte Stand ist noch der alte: vor der Absage wird neu gemessen


def test_fehlende_datei_und_ausgefallener_cache_stoeren_nicht(org: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    anhang = _anhang(org, 400)

    def kaputt(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("Redis nicht erreichbar")

    for name in ("get", "set", "incr"):
        monkeypatch.setattr(speicher.cache, name, kaputt)
    assert speicher.stand(org).belegt >= 400
    _anhang(org, 200)
    anhang.file.storage.delete(str(anhang.file.name))
    assert 200 <= speicher.stand(org).belegt < 400


def test_ausnahmen_werden_nie_abgelehnt(org: Any) -> None:
    """Niederschriften, Einreichungen und Support-Anlagen scheitern nicht am Platz, zählen aber mit."""
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt", speicher_gb=1)
    SessionFileBlob.objects.create(
        tenant=tenant, sha256="0" * 64, size=1500, file=ContentFile(b"z" * 1500, name="n.pdf")
    )
    assert speicher.stand(tenant, neu=True).belegt >= 1500
    with pytest.raises(SpeicherVollError):
        speicher.pruefen(tenant, 1)

    _anhang(org, 1900)
    anfrage = SupportTicket.objects.create(organization=org, subject="Mehr Speicher")
    SupportTicketAttachment.objects.create(ticket=anfrage, file=ContentFile(b"s" * 500, name="s.png"), filename="s.png")


def test_jedes_dateifeld_hat_einen_weg_und_die_ausnahmen_gibt_es() -> None:
    """Ein neues Dateifeld zählt von selbst mit; ein umbenanntes darf nicht unbemerkt aus den Ausnahmen fallen."""
    dateien = {f"{e.model}.{e.field}" for e in ENCRYPTED_FIELDS if e.form is Speicherform.DATEI}
    assert dateien >= speicher.OHNE_SPERRE
    gefunden = {
        f"{feld.model._meta.label}.{feld.name}"
        for mandant in (apps.get_model("tenants.Organization")(), SessionTenant())
        for feld, _weg in speicher._felder(mandant)
    }
    assert gefunden == dateien - speicher.NICHT_GEZAEHLT


@pytest.mark.parametrize(
    ("belegt", "grenze", "text", "knapp"),
    [
        (0, 50 * 1024**3, "0 B von 50 GB belegt", False),
        (int(12.3 * 1024**3), 50 * 1024**3, "12,3 GB von 50 GB belegt", False),
        (40 * 1024**3, 50 * 1024**3, "40 GB von 50 GB belegt", True),
        (5 * 1024**2, 0, "5 MB belegt", False),
    ],
)
def test_anzeige(belegt: int, grenze: int, text: str, knapp: bool) -> None:
    stand = speicher.Stand(belegt, grenze)
    assert (stand.text, stand.knapp) == (text, knapp)


def test_betrieb_erfaehrt_von_fast_vollen_organisationen(org: Any) -> None:
    assert [b.ok for b in service_levels.pruefe_speicherkontingente()] == [True]
    _anhang(org, 1600)
    befunde = service_levels.pruefe_speicherkontingente()
    assert [(b.ok, b.titel) for b in befunde] == [(False, f"Speicher von {org.name}")]
    assert "von 2 KB belegt" in befunde[0].detail
