"""
Rückweg der Verschlüsselung in Session (#1695).

- Die Sperren der Migrationen brechen ab, solange Geheimtext oder ein zu langer einzeiliger Wert in einer Spalte
  steht, die der Rückweg wieder auf ``varchar(n)`` begrenzt; nach ``inhalte_verschluesseln --rueckwaerts`` ist der
  Weg frei und der Klartext unverändert.
- Der Modellstand einer Migration (``post_migrate``) findet den Mandanten über das Verzeichnis.
- ``filtern`` weist einen Weg über einen Fremdschlüssel auf ein verschlüsseltes Feld ab.
"""

from __future__ import annotations

import importlib
import io
from datetime import date, timedelta
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.core.management import call_command
from django.db import connection, models
from django.db.migrations.executor import MigrationExecutor
from django.db.models.functions import Cast
from django.test import override_settings
from django.utils import timezone

from apps.common.feldverschluesselung import PRAEFIX, cache_leeren, filtern, fuer_update
from apps.session.models import (
    SessionAgendaItem,
    SessionBody,
    SessionLegislativeTerm,
    SessionMeeting,
    SessionNumberRange,
    SessionOrganization,
    SessionPaper,
    SessionPaperVersion,
    SessionStandardAgendaItem,
    SessionTenant,
)
from apps.session.services import body_service, paper_version_service

pytestmark = pytest.mark.django_db

#: (Migration, Modell, Feld, Wert): je verschlüsseltes Feld ein Wert, der nicht leer ist
FAELLE: list[tuple[str, str, str, Any]] = [
    ("0081_verschluesselte_inhaltstexte", "SessionAgendaItem", "implementation_public_note", "Stand für alle"),
    ("0081_verschluesselte_inhaltstexte", "SessionAgendaItem", "implementation_recipient", "B" * 255),
    ("0081_verschluesselte_inhaltstexte", "SessionAgendaItem", "protocol_note", "Protokoll " * 50),
    ("0081_verschluesselte_inhaltstexte", "SessionAgendaItem", "resolution_text", "Beschluss"),
    ("0081_verschluesselte_inhaltstexte", "SessionBody", "local_rules", {"recording_audio": True}),
    ("0081_verschluesselte_inhaltstexte", "SessionMeeting", "cancellation_reason", "Sturm"),
    ("0081_verschluesselte_inhaltstexte", "SessionMeeting", "locality", "L" * 100),
    ("0081_verschluesselte_inhaltstexte", "SessionMeeting", "location", "O" * 500),
    ("0081_verschluesselte_inhaltstexte", "SessionMeeting", "postal_code", "1234567890"),
    ("0081_verschluesselte_inhaltstexte", "SessionMeeting", "public_access_note", "N" * 500),
    ("0081_verschluesselte_inhaltstexte", "SessionMeeting", "public_access_url", "https://stream.example.org/rat"),
    ("0081_verschluesselte_inhaltstexte", "SessionMeeting", "room", "R" * 100),
    ("0081_verschluesselte_inhaltstexte", "SessionMeeting", "street_address", "S" * 255),
    ("0081_verschluesselte_inhaltstexte", "SessionOrganization", "default_meeting_location", "D" * 255),
    ("0081_verschluesselte_inhaltstexte", "SessionOrganization", "meeting_frequency", "M" * 100),
    ("0081_verschluesselte_inhaltstexte", "SessionPaper", "financial_impact_note", "Kosten"),
    ("0081_verschluesselte_inhaltstexte", "SessionPaper", "main_text", "Sachverhalt"),
    ("0081_verschluesselte_inhaltstexte", "SessionPaper", "resolution_text", "Vorschlag"),
    ("0081_verschluesselte_inhaltstexte", "SessionPaperVersion", "details", {"amt": "Bauamt"}),
    ("0081_verschluesselte_inhaltstexte", "SessionPaperVersion", "financial_impact_note", "Kosten V"),
    ("0081_verschluesselte_inhaltstexte", "SessionPaperVersion", "main_text", "Sachverhalt V"),
    ("0081_verschluesselte_inhaltstexte", "SessionPaperVersion", "note", "V" * 300),
    ("0081_verschluesselte_inhaltstexte", "SessionPaperVersion", "resolution_text", "Vorschlag V"),
    ("0082_verschluesselte_titel", "SessionAgendaItem", "name", "Personalangelegenheit"),
    ("0082_verschluesselte_titel", "SessionMeeting", "name", "T" * 500),
    ("0082_verschluesselte_titel", "SessionPaper", "name", "Grundstücksverkauf"),
    ("0082_verschluesselte_titel", "SessionPaperVersion", "name", "Grundstücksverkauf, Fassung 1"),
    ("0083_verschluesselte_stammnamen", "SessionBody", "name", "K" * 255),
    ("0083_verschluesselte_stammnamen", "SessionBody", "short_name", "Stadt R."),
    ("0083_verschluesselte_stammnamen", "SessionLegislativeTerm", "name", "Wahlperiode 2025–2030"),
    ("0083_verschluesselte_stammnamen", "SessionNumberRange", "name", "N" * 100),
    ("0083_verschluesselte_stammnamen", "SessionOrganization", "name", "Personalkommission"),
    ("0083_verschluesselte_stammnamen", "SessionOrganization", "short_name", "PK"),
    ("0083_verschluesselte_stammnamen", "SessionStandardAgendaItem", "name", "Genehmigung der Niederschrift"),
]

#: (Migration, Modell, einzeiliges Feld, frühere Länge): je Migration ein Beispiel
ZU_LANG: list[tuple[str, str, str, int]] = [
    ("0081_verschluesselte_inhaltstexte", "SessionMeeting", "room", 100),
    ("0082_verschluesselte_titel", "SessionPaper", "name", 500),
    ("0083_verschluesselte_stammnamen", "SessionNumberRange", "name", 100),
]


def _rueckweg(migration: str) -> Any:
    return importlib.import_module(f"apps.session.migrations.{migration}").rueckweg_pruefen


def _roh(modell: type[models.Model], pk: Any, feld: str) -> Any:
    return (
        modell._base_manager.filter(pk=pk)
        .annotate(_roh=Cast(feld, output_field=models.TextField()))
        .values_list("_roh", flat=True)
        .get()
    )


@pytest.fixture
def welt() -> dict[str, models.Model]:
    """Alles im Klartext angelegt (Schalter aus), damit nur das geprüfte Feld verschlüsselt ist."""
    with override_settings(FELDVERSCHLUESSELUNG=False):
        tenant = SessionTenant.objects.create(name="Stadt Rückweg", slug="rueckweg")
        body = body_service.default_body(tenant)
        org = SessionOrganization.objects.create(tenant=tenant, name="Rat")
        meeting = SessionMeeting.objects.create(
            tenant=tenant, name="Rat", organization=org, start=timezone.now() + timedelta(days=3), is_public=True
        )
        item = SessionAgendaItem.objects.create(meeting=meeting, number="1", order=1, name="TOP 1")
        paper = SessionPaper.objects.create(tenant=tenant, name="Vorlage", is_public=True)
        version = paper_version_service.snapshot(paper, trigger=SessionPaperVersion.TRIGGER_MANUAL)
        periode = SessionLegislativeTerm.objects.create(tenant=tenant, name="2020–2025", start_date=date(2020, 11, 1))
        kreis = SessionNumberRange.objects.create(tenant=tenant, body=body, name="Vorlagen", pattern="V/{jahr}/{lfd:4}")
        standard_top = SessionStandardAgendaItem.objects.create(tenant=tenant, name="Eröffnung", order=1)
    return {
        "SessionTenant": tenant,
        "SessionBody": body,
        "SessionOrganization": org,
        "SessionMeeting": meeting,
        "SessionAgendaItem": item,
        "SessionPaper": paper,
        "SessionPaperVersion": version,
        "SessionLegislativeTerm": periode,
        "SessionNumberRange": kreis,
        "SessionStandardAgendaItem": standard_top,
    }


@pytest.mark.parametrize(("migration", "modell", "feld", "wert"), FAELLE, ids=[f"{m}.{f}" for _, m, f, _ in FAELLE])
def test_sperre_bis_zum_rueckweg_des_felds(
    welt: dict[str, models.Model], migration: str, modell: str, feld: str, wert: Any
) -> None:
    objekt = welt[modell]
    type(objekt)._base_manager.filter(pk=objekt.pk).update(**fuer_update(objekt, {feld: wert}))
    assert PRAEFIX in str(_roh(type(objekt), objekt.pk, feld))
    with pytest.raises(RuntimeError, match=modell):
        _rueckweg(migration)(django_apps, None)

    with override_settings(FELDVERSCHLUESSELUNG=False):
        call_command(
            "inhalte_verschluesseln", "--rueckwaerts", "--feld", f"session.{modell}.{feld}", stdout=io.StringIO()
        )
    cache_leeren()
    _rueckweg(migration)(django_apps, None)
    assert PRAEFIX not in str(_roh(type(objekt), objekt.pk, feld))
    assert getattr(type(objekt)._base_manager.get(pk=objekt.pk), feld) == wert


@pytest.mark.parametrize(("migration", "modell", "feld", "laenge"), ZU_LANG)
def test_sperre_bei_zu_langem_klartext(
    welt: dict[str, models.Model], migration: str, modell: str, feld: str, laenge: int
) -> None:
    """``update()`` mit ausgeschaltetem Schalter prüft keine Länge; der Typwechsel zurück kürzte still."""
    objekt = welt[modell]
    with override_settings(FELDVERSCHLUESSELUNG=False):
        type(objekt)._base_manager.filter(pk=objekt.pk).update(**{feld: "x" * (laenge + 1)})
        with pytest.raises(RuntimeError, match=f"{modell}.{feld} länger als {laenge}"):
            _rueckweg(migration)(django_apps, None)
        type(objekt)._base_manager.filter(pk=objekt.pk).update(**{feld: "x" * laenge})
    _rueckweg(migration)(django_apps, None)


def test_post_migrate_legt_fehlende_standardkoerperschaft_an() -> None:
    """``assign_missing`` arbeitet mit dem Modellstand der Migrationen; den Mandanten nennt dort das Verzeichnis."""
    tenant = SessionTenant.objects.create(name="Stadt Nachzügler", slug="nachzuegler")
    SessionBody.objects.filter(tenant=tenant).delete()
    modellstand = MigrationExecutor(connection).loader.project_state().apps

    assert body_service.assign_missing(modellstand)["bodies"] == 1
    koerperschaft = SessionBody.objects.get(tenant=tenant, is_default=True)
    assert koerperschaft.name == "Stadt Nachzügler"
    assert koerperschaft.get_encryption_organization() == tenant


def test_filtern_ueber_fremdschluessel_auf_geheimtext_ist_ein_fehler(welt: dict[str, models.Model]) -> None:
    org = welt["SessionOrganization"]
    SessionOrganization.objects.filter(pk=org.pk).update(**fuer_update(org, {"default_meeting_location": "Ratssaal"}))
    with pytest.raises(ValueError, match="Fremdschlüssel"):
        filtern(SessionMeeting.objects.all(), organization__default_meeting_location="Ratssaal")

    gremien = filtern(SessionOrganization.objects.all(), default_meeting_location="Ratssaal")
    assert list(filtern(SessionMeeting.objects.all(), organization__in=gremien)) == [welt["SessionMeeting"]]


@pytest.mark.parametrize(
    ("migration", "modell", "feld"),
    [
        ("0080_verschluesselte_mandantendaten", "SessionTenant", "settings"),
        ("0081_verschluesselte_inhaltstexte", "SessionBody", "local_rules"),
        ("0081_verschluesselte_inhaltstexte", "SessionPaperVersion", "details"),
    ],
)
def test_klartext_json_mit_praefix_im_inhalt_sperrt_nicht(
    welt: dict[str, models.Model], migration: str, modell: str, feld: str
) -> None:
    """Nur ein verschlüsselter JSON-String an der Wurzel hält auf, nicht ``enc:v1:`` irgendwo im Klartext-Objekt."""
    objekt = welt[modell]
    klartext = {"hinweis": f"Format {PRAEFIX} …", PRAEFIX: [PRAEFIX]}
    with override_settings(FELDVERSCHLUESSELUNG=False):
        type(objekt)._base_manager.filter(pk=objekt.pk).update(**{feld: klartext})
    assert PRAEFIX in str(_roh(type(objekt), objekt.pk, feld))
    _rueckweg(migration)(django_apps, None)

    type(objekt)._base_manager.filter(pk=objekt.pk).update(**fuer_update(objekt, {feld: klartext}))
    with pytest.raises(RuntimeError, match=modell):
        _rueckweg(migration)(django_apps, None)
