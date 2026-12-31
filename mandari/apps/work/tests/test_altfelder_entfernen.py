# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rückbau der Altfelder nach Etappe 0 (Issue #481): accounts/0020, common/0020 und work/0134.

Gelöscht wird, was der Code seit v0.12.0 nicht mehr kennt. Was er erst jetzt nicht mehr nutzt, verlässt nur den
Modellstand: Das vorherige Image muss nach einem Rückfall ohne Rückbau der Migration weiterlaufen.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from apps.common.tests import factories
from apps.work.faction.models import FactionAgendaItem, FactionMeeting
from apps.work.tasks.models import Task, TaskActivity

VORHER = [
    ("accounts", "0019_nutzungsbedingungen"),
    ("common", "0019_konto_personenschluessel"),
    ("work", "0133_rueckmeldung_bearbeitung"),
]
NACHHER = [
    ("accounts", "0020_alttabellen_entfernen"),
    ("common", "0020_mail_backend_spalte_entfernen"),
    ("work", "0134_altfelder_entfernen"),
]
ALTTABELLEN = {"accounts_trusteddevice", "accounts_passwordresettoken"}
KOPIE_AM_TOP = {"has_decision", "votes_for", "votes_against", "votes_abstain", "decision_encrypted"}

fabrik: Any = factories

pytestmark = [pytest.mark.migrationen, pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def _neuester_stand_danach() -> Iterator[None]:
    yield
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())


def _migrieren(ziele: list[tuple[str, str]]) -> None:
    MigrationExecutor(connection).migrate(ziele)


def _vorheriges_image() -> Any:
    """Die Modelle, wie sie ein Image ohne diese Migrationen kennt."""
    return MigrationExecutor(connection).loader.project_state(VORHER).apps


def _spalten(tabelle: str) -> set[str]:
    with connection.cursor() as cursor:
        return {spalte.name for spalte in connection.introspection.get_table_description(cursor, tabelle)}


def _tabellen() -> set[str]:
    with connection.cursor() as cursor:
        return set(connection.introspection.table_names(cursor))


def _anzahl(tabelle: str) -> int:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT count(*) FROM {tabelle}")
        zeile = cursor.fetchone()
    return int(zeile[0])


def _alter_kommentar(aufgabe: Task, autor: Any, inhalt: str, am: datetime) -> None:
    kennung = [uuid.uuid4(), aufgabe.pk, autor.pk]
    werte = kennung if connection.vendor == "postgresql" else [wert.hex for wert in kennung]
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO work_taskcomment (id, task_id, author_id, content, created_at, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [*werte, inhalt, am, am],
        )


def test_rueckbau_loescht_nur_was_der_code_nicht_mehr_kennt() -> None:
    org = fabrik.OrganizationFactory()
    mitglied = fabrik.MembershipFactory(organization=org)
    aufgabe = Task.objects.create(organization=org, title="Stellungnahme", created_by=mitglied)
    # So hat work/0027 die Kommentare übernommen: Inhalt gleich, Zeitpunkt der Migration
    uebernahme = MigrationRecorder.Migration.objects.get(app="work", name__startswith="0027_").applied
    for inhalt in ("Entwurf liegt vor", "Danke", "Danke"):
        kopie = TaskActivity.objects.create(task=aufgabe, actor=mitglied, activity_type="comment", content=inhalt)
        TaskActivity.objects.filter(pk=kopie.pk).update(created_at=uebernahme)
    # Danach geschrieben, einmal mit dem Text eines alten Kommentars, der nie übernommen wurde
    neuere = [
        TaskActivity.objects.create(task=aufgabe, actor=mitglied, activity_type="comment", content=inhalt)
        for inhalt in ("Ohne Gegenstück", "Erst später")
    ]

    _migrieren(VORHER)
    assert _tabellen() >= ALTTABELLEN
    assert "target_meeting_id" in _spalten("work_motion")
    assert "email_backend" in _spalten("common_sitesettings")
    tage = [datetime(2026, 1, tag, 9, 30, tzinfo=UTC) for tag in (5, 6, 7, 8)]
    for inhalt, am in zip(("Entwurf liegt vor", "Danke", "Danke", "Ohne Gegenstück"), tage, strict=True):
        _alter_kommentar(aufgabe, mitglied, inhalt, am)

    _migrieren(NACHHER)

    assert not _tabellen() & ALTTABELLEN
    assert "target_meeting_id" not in _spalten("work_motion")
    assert "email_backend" not in _spalten("common_sitesettings")
    # Bleiben für das vorherige Image stehen
    assert _spalten("work_factionagendaitem") >= KOPIE_AM_TOP
    assert "migrated_to_paper_comment_id" in _spalten("work_agendaitemnote")
    assert _spalten("work_motionshare") >= {"role_id", "organization_id", "party_group_id", "body_id"}
    # Die Originale sind weg; der Verlauf hat jeden Kommentar einmal, mit seinem ursprünglichen Zeitpunkt
    assert _anzahl("work_taskcomment") == 0
    verlauf = TaskActivity.objects.filter(task=aufgabe, activity_type="comment").order_by("created_at")
    assert [(eintrag.content, eintrag.created_at) for eintrag in verlauf] == [
        ("Entwurf liegt vor", tage[0]),
        ("Danke", tage[1]),
        ("Danke", tage[2]),
        ("Ohne Gegenstück", tage[3]),
        *[(eintrag.content, eintrag.created_at) for eintrag in neuere],
    ]
    assert {eintrag.actor_id for eintrag in verlauf} == {mitglied.pk}


def test_vorheriges_image_laeuft_ohne_rueckbau_weiter() -> None:
    """Rückfall: Neue TOPs ohne die Altspalten sind lesbar, das ältere Modell schreibt weiter hinein."""
    _migrieren(NACHHER)
    org = fabrik.OrganizationFactory()
    mitglied = fabrik.MembershipFactory(organization=org)
    sitzung = FactionMeeting.objects.create(organization=org, title="Fraktionssitzung", start=timezone.now())
    neu = FactionAgendaItem.objects.create(meeting=sitzung, number="1", title="Haushalt")
    aufgabe = Task.objects.create(organization=org, title="Stellungnahme", created_by=mitglied)

    alt = _vorheriges_image()
    TopVorher = alt.get_model("work", "FactionAgendaItem")
    top = TopVorher.objects.get(pk=neu.pk)
    assert (top.has_decision, top.votes_for, top.votes_against, top.votes_abstain) == (False, 0, 0, 0)
    top.has_decision, top.votes_for = True, 5
    top.save(update_fields=["has_decision", "votes_for"])
    assert TopVorher.objects.get(pk=neu.pk).votes_for == 5

    # Alte Aufgabenkommentare: Tabelle vorhanden und leer, das Löschen einer Aufgabe geht mit beiden Ständen
    assert not alt.get_model("work", "TaskComment").objects.filter(task_id=aufgabe.pk).exists()
    aufgabe.delete()
    assert not alt.get_model("work", "Task").objects.filter(pk=aufgabe.pk).exists()


def test_modellstand_enthaelt_keine_altfelder() -> None:
    stand = MigrationExecutor(connection).loader.project_state(NACHHER)
    assert ("work", "taskcomment") not in stand.models
    assert ("accounts", "trusteddevice") not in stand.models
    assert not KOPIE_AM_TOP & set(stand.models["work", "factionagendaitem"].fields)
    assert "email_backend" not in stand.models["common", "sitesettings"].fields
    assert "target_meeting" not in stand.models["work", "motion"].fields
