"""
Reste aus der Prüfung der Verschlüsselung (#1695): ``bulk_create`` von Mandanten und die Formularfelder früherer
URL- und E-Mail-Felder.
"""

from __future__ import annotations

from typing import Any

import pytest
from django import forms
from django.db import models
from django.db.models.functions import Cast

from apps.common.feldverschluesselung import PRAEFIX
from apps.session.models import SessionTenant
from apps.tenants.models import Organization

pytestmark = pytest.mark.django_db


def _roh(model: type[models.Model], pk: Any, feld: str) -> str:
    return str(
        model._base_manager.filter(pk=pk)
        .annotate(_roh=Cast(feld, output_field=models.TextField()))
        .values_list("_roh", flat=True)
        .get()
    )


@pytest.mark.parametrize("modell", [Organization, SessionTenant])
def test_bulk_create_bringt_den_eigenen_schluessel_mit(modell: type[models.Model]) -> None:
    neu = modell.objects.bulk_create(  # type: ignore[attr-defined]
        [modell(name=f"Mandant {i}", slug=f"bulk-{i}", website=f"https://m{i}.example.org") for i in range(2)]
    )

    for zeile in neu:
        geladen: Any = modell.objects.get(pk=zeile.pk)  # type: ignore[attr-defined]
        assert geladen.encryption_key
        assert geladen.website == zeile.website
        assert _roh(modell, zeile.pk, "website").startswith(PRAEFIX)
    assert neu[0].encryption_key != neu[1].encryption_key


def test_bulk_create_mit_update_conflicts_abgewiesen() -> None:
    """Bei einem Konflikt bliebe der alte Schlüssel, die neuen Werte stünden unter einem anderen: unlesbar."""
    with pytest.raises(ValueError, match="Konfliktbehandlung"):
        Organization.objects.bulk_create(
            [Organization(name="A", slug="konflikt")],
            update_conflicts=True,
            unique_fields=["slug"],
            update_fields=["website"],
        )
    # Auch positionsweise übergeben (Signatur von Django: objs, batch_size, ignore_conflicts, update_conflicts, …)
    with pytest.raises(ValueError, match="Konfliktbehandlung"):
        Organization.objects.bulk_create([Organization(name="A", slug="konflikt")], None, False, True)


def test_bulk_create_mit_ignore_conflicts_abgewiesen() -> None:
    """Übersprungene Zeile: Das Objekt trüge einen Schlüssel, den die Datenbank nie bekam."""
    vorhanden = Organization.objects.create(name="Bestand", slug="bestand")
    schluessel = vorhanden.encryption_key
    with pytest.raises(ValueError, match="Konfliktbehandlung"):
        Organization.objects.bulk_create(
            [Organization(pk=vorhanden.pk, name="X", slug="bestand")], ignore_conflicts=True
        )
    assert Organization.objects.get(pk=vorhanden.pk).encryption_key == schluessel


def test_bulk_create_behaelt_einen_gesetzten_schluessel() -> None:
    vorlage = Organization.objects.create(name="Vorlage", slug="vorlage")
    (neu,) = Organization.objects.bulk_create(
        [Organization(name="Kopie", slug="kopie", encryption_key=vorlage.encryption_key)]
    )
    assert Organization.objects.get(pk=neu.pk).encryption_key == vorlage.encryption_key


class _Formular(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = SessionTenant
        fields = ["website", "contact_email", "oparl_license"]


def test_adresse_ohne_schema_wird_wie_vorher_ergaenzt() -> None:
    formular = _Formular(data={"website": "example.org", "contact_email": " info@example.org ", "oparl_license": ""})

    assert formular.is_valid(), formular.errors
    assert formular.cleaned_data["website"] == "https://example.org"
    assert formular.cleaned_data["contact_email"] == "info@example.org"
    assert isinstance(formular.fields["website"], forms.URLField)
    assert formular.fields["website"].max_length == 200
    assert isinstance(formular.fields["contact_email"], forms.EmailField)


def test_ungueltige_adresse_weiter_abgewiesen() -> None:
    formular = _Formular(data={"website": "kein schema da", "contact_email": "keine-adresse", "oparl_license": ""})

    assert not formular.is_valid()
    assert set(formular.errors) == {"website", "contact_email"}
