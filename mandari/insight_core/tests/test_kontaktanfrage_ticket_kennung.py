# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Die Kontaktanfrage des Bürgerportals verweist mit einer Kennung auf das Support-Ticket in Work, ohne Fremdschlüssel
und ohne Abhängigkeit von einer Migration von Work (Issue #1594, ADR „Installationsprofile“, Stufe 2).
"""

from __future__ import annotations

import importlib
import uuid
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.contrib.admin.sites import site
from django.db import connection
from django.db.migrations.loader import MigrationLoader

from insight_core.admin import ContactRequestAdmin
from insight_core.models import ContactRequest

umstellung = importlib.import_module("insight_core.migrations.0081_kontaktanfrage_ticket_als_kennung")


def test_verweis_ist_keine_beziehung() -> None:
    feld = ContactRequest._meta.get_field("linked_ticket")
    assert not feld.is_relation
    # Dieselbe Spalte wie der frühere Fremdschlüssel: Die Werte bleiben, alter Code läuft während der Migration weiter
    assert feld.column == "linked_ticket_id"


def test_keine_migration_des_buergerportals_haengt_an_work() -> None:
    graph = MigrationLoader(None, ignore_no_migrations=True).graph
    eltern = {
        eltern.key
        for schluessel, knoten in graph.node_map.items()
        if schluessel[0] == "insight_core"
        for eltern in knoten.parents
    }
    assert not [key for key in eltern if key[0] == "work"]


class _Editor:
    """Schema-Editor mit festen Regeln der Tabelle; merkt sich die ausgeführten Anweisungen."""

    def __init__(self, vendor: str, regeln: dict[str, dict[str, Any]]) -> None:
        self.ausgefuehrt: list[str] = []
        self.neu_aufgebaut: list[Any] = []
        self.connection = SimpleNamespace(
            vendor=vendor,
            cursor=lambda: nullcontext(None),
            introspection=SimpleNamespace(get_constraints=lambda cursor, tabelle: regeln),
        )

    def quote_name(self, name: str) -> str:
        return f'"{name}"'

    def execute(self, sql: str) -> None:
        self.ausgefuehrt.append(sql)

    def _remake_table(self, model: Any) -> None:
        self.neu_aufgebaut.append(model)


def _regel(spalten: list[str], **art: Any) -> dict[str, Any]:
    return {"columns": spalten, "primary_key": False, "unique": False, "foreign_key": None, "index": False, **art}


def test_bestehende_datenbank_verliert_fremdschluessel_und_index() -> None:
    editor = _Editor(
        "postgresql",
        {
            "contact_requests_linked_ticket_id_fk_work": _regel(
                ["linked_ticket_id"], foreign_key=("work_supportticket", "id")
            ),
            "contact_requests_linked_ticket_id_idx": _regel(["linked_ticket_id"], index=True),
            "contact_requests_pkey": _regel(["id"], primary_key=True, unique=True, index=True),
            "contact_requests_status_idx": _regel(["status"], index=True),
        },
    )

    umstellung.fremdschluessel_entfernen(None, editor)

    assert editor.ausgefuehrt == [
        'ALTER TABLE "contact_requests" DROP CONSTRAINT "contact_requests_linked_ticket_id_fk_work"',
        'DROP INDEX IF EXISTS "contact_requests_linked_ticket_id_idx"',
    ]


def test_ohne_fremdschluessel_nichts_zu_tun() -> None:
    neu = _Editor("postgresql", {"contact_requests_pkey": _regel(["id"], primary_key=True, unique=True)})
    umstellung.fremdschluessel_entfernen(None, neu)
    assert neu.ausgefuehrt == []

    sqlite = _Editor("sqlite", {"contact_requests_pkey": _regel(["id"], primary_key=True, unique=True)})
    umstellung.fremdschluessel_entfernen(None, sqlite)
    assert sqlite.ausgefuehrt == [] and sqlite.neu_aufgebaut == []


def test_sqlite_mit_altem_fremdschluessel_baut_die_tabelle_neu() -> None:
    """SQLite entfernt einen Fremdschlüssel nur über den Neuaufbau der Tabelle aus dem Zustand der Migrationen."""
    modell = object()
    apps = SimpleNamespace(
        get_model=lambda app, name: modell if (app, name) == ("insight_core", "ContactRequest") else None
    )
    sqlite = _Editor("sqlite", {"fk_0": _regel(["linked_ticket_id"], foreign_key=("work_supportticket", "id"))})

    umstellung.fremdschluessel_entfernen(apps, sqlite)

    assert sqlite.neu_aufgebaut == [modell] and sqlite.ausgefuehrt == []


@pytest.mark.django_db
def test_postgresql_mit_altem_fremdschluessel_verliert_ihn_wirklich() -> None:
    """Wie in Produktion: Fremdschlüssel und Index aus der alten Fassung von 0010 sind nach der Umstellung weg."""
    if connection.vendor != "postgresql":
        pytest.skip("nur PostgreSQL: SQLite baut die Tabelle neu auf (eigener Test)")
    tickets = django_apps.get_model("work", "SupportTicket")._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            'ALTER TABLE "contact_requests" ADD CONSTRAINT "contact_requests_linked_ticket_id_fk_alt" '
            f'FOREIGN KEY ("linked_ticket_id") REFERENCES "{tickets}" ("id") DEFERRABLE INITIALLY DEFERRED'
        )
        cursor.execute(
            'CREATE INDEX "contact_requests_linked_ticket_id_alt" ON "contact_requests" ("linked_ticket_id")'
        )

    with connection.schema_editor() as editor:
        umstellung.fremdschluessel_entfernen(None, editor)

    with connection.cursor() as cursor:
        regeln = connection.introspection.get_constraints(cursor, "contact_requests")
    assert not [name for name, regel in regeln.items() if regel["columns"] == ["linked_ticket_id"]]


def test_admin_verlinkt_das_ticket_ueber_den_namen_der_seite() -> None:
    admin = ContactRequestAdmin(ContactRequest, site)
    kennung = uuid.uuid4()

    assert admin.ticket_in_work(ContactRequest()) == "–"
    verweis = str(admin.ticket_in_work(ContactRequest(linked_ticket=kennung)))
    assert f"/work/supportticket/{kennung}/change/" in verweis and "Ticket öffnen" in verweis


def test_admin_ohne_work_nennt_nur_die_kennung(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.common import module

    monkeypatch.setattr(module, "aktiv", lambda kennung: kennung != module.WORK)
    kennung = uuid.uuid4()

    anzeige = ContactRequestAdmin(ContactRequest, site).ticket_in_work(ContactRequest(linked_ticket=kennung))

    assert anzeige == f"{kennung} (Work ist abgeschaltet)"
