# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zustellung von Benachrichtigungen per E-Mail (Issue #1987): ``email_ab`` (ab wann) und ``email_buendel`` (welche Mail).

1. Zwei neue, leere Spalten ohne Vorgabewert (auf PostgreSQL ohne Umschreiben der Tabelle).
2. Drei Teilindizes nur über gesetzte Werte, auf PostgreSQL mit ``CREATE INDEX CONCURRENTLY`` (blockiert keine
   Schreibzugriffe), daher ohne umschließende Transaktion. Reste eines abgebrochenen Laufs werden vorher entfernt
   (Muster aus ``work/0068``).

Rein additiv: Ein älteres Image kennt die Spalten nicht und verschickt Mails wie bisher sofort. Bestehende
Benachrichtigungen bleiben ohne Planung, zu ihnen geht keine Mail nachträglich hinaus.
"""

from django.db import migrations, models

INDIZES = {
    "work_notif_mail_offen": '("email_ab") WHERE ("email_ab" IS NOT NULL AND "email_buendel" IS NULL)',
    "work_notif_mail_person": '("recipient_id", "email_ab") WHERE "email_ab" IS NOT NULL',
    "work_notif_mail_buendel": '("email_buendel") WHERE "email_buendel" IS NOT NULL',
}


def _concurrently(schema_editor):
    return "CONCURRENTLY" if schema_editor.connection.vendor == "postgresql" else ""


def _ungueltig(schema_editor, name):
    """Ist ein gleichnamiger Index von einem abgebrochenen ``CONCURRENTLY``-Lauf übrig (nur PostgreSQL)?"""
    if schema_editor.connection.vendor != "postgresql":
        return False
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT NOT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = %s AND pg_catalog.pg_table_is_visible(c.oid)",
            [name],
        )
        zeile = cursor.fetchone()
    return bool(zeile and zeile[0])


def indizes_anlegen(apps, schema_editor):
    c = _concurrently(schema_editor)
    for name, spalten in INDIZES.items():
        if _ungueltig(schema_editor, name):
            schema_editor.execute(f'DROP INDEX {c} IF EXISTS "{name}"')
        schema_editor.execute(f'CREATE INDEX {c} IF NOT EXISTS "{name}" ON "work_notification" {spalten}')


def indizes_entfernen(apps, schema_editor):
    for name in INDIZES:
        schema_editor.execute(f'DROP INDEX {_concurrently(schema_editor)} IF EXISTS "{name}"')


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("work", "0125_website"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="email_ab",
            field=models.DateTimeField(blank=True, editable=False, null=True, verbose_name="E-Mail geplant ab"),
        ),
        migrations.AddField(
            model_name="notification",
            name="email_buendel",
            field=models.UUIDField(blank=True, editable=False, null=True, verbose_name="Kennung der E-Mail"),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddIndex(
                    model_name="notification",
                    index=models.Index(
                        fields=["email_ab"],
                        condition=models.Q(("email_ab__isnull", False), ("email_buendel__isnull", True)),
                        name="work_notif_mail_offen",
                    ),
                ),
                migrations.AddIndex(
                    model_name="notification",
                    index=models.Index(
                        fields=["recipient", "email_ab"],
                        condition=models.Q(("email_ab__isnull", False)),
                        name="work_notif_mail_person",
                    ),
                ),
                migrations.AddIndex(
                    model_name="notification",
                    index=models.Index(
                        fields=["email_buendel"],
                        condition=models.Q(("email_buendel__isnull", False)),
                        name="work_notif_mail_buendel",
                    ),
                ),
            ],
            database_operations=[migrations.RunPython(indizes_anlegen, indizes_entfernen)],
        ),
    ]
