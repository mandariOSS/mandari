# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kontaktanfrage ohne Fremdschlüssel auf das Support-Ticket in Work (Issue #1594, ADR „Installationsprofile“, Stufe 2).

``ContactRequest.linked_ticket`` ist seit 0010 im Zustand eine Kennung in der Spalte ``linked_ticket_id``. Neue
Datenbanken haben den Fremdschlüssel nie bekommen; bestehende verlieren hier Fremdschlüssel und Index auf
``work_supportticket``. Die Werte bleiben stehen. Alter Code läuft weiter: Er liest und schreibt dieselbe Spalte.
Rückwärts legt die Migration den Fremdschlüssel nicht wieder an.
"""

from __future__ import annotations

from typing import Any

from django.db import migrations, models

TABELLE = "contact_requests"
SPALTE = "linked_ticket_id"


def fremdschluessel_entfernen(apps: Any, schema_editor: Any) -> None:
    verbindung = schema_editor.connection
    if verbindung.vendor not in ("postgresql", "sqlite"):
        return
    with verbindung.cursor() as cursor:
        regeln = verbindung.introspection.get_constraints(cursor, TABELLE)
    if verbindung.vendor == "sqlite":
        # SQLite kann einen Fremdschlüssel nicht einzeln entfernen: Tabelle aus dem Zustand (ohne ihn) neu aufbauen,
        # aber nur, wenn eine ältere Datenbank ihn noch hat
        if any(regel["foreign_key"] and regel["columns"] == [SPALTE] for regel in regeln.values()):
            schema_editor._remake_table(apps.get_model("insight_core", "ContactRequest"))
        return
    tabelle = schema_editor.quote_name(TABELLE)
    for name, regel in sorted(regeln.items()):
        if regel["columns"] != [SPALTE] or regel["primary_key"] or regel["unique"]:
            continue
        if regel["foreign_key"]:
            schema_editor.execute(f"ALTER TABLE {tabelle} DROP CONSTRAINT {schema_editor.quote_name(name)}")
        elif regel["index"]:
            schema_editor.execute(f"DROP INDEX IF EXISTS {schema_editor.quote_name(name)}")


class Migration(migrations.Migration):
    dependencies = [
        ("insight_core", "0080_buergerdaten_verschluesselt"),
    ]

    operations = [
        migrations.RunPython(fremdschluessel_entfernen, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="contactrequest",
            name="linked_ticket",
            field=models.UUIDField(
                blank=True,
                db_column="linked_ticket_id",
                help_text="Kennung des Support-Tickets in Work (aus der Adresse der Ticketseite im Admin).",
                null=True,
                verbose_name="Verknüpftes Ticket",
            ),
        ),
    ]
