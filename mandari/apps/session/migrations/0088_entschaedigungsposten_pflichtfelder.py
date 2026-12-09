# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Entschädigungsposten (Issue #152): Mandant und Person sind nach der Übernahme (0087) Pflicht.

Ältere Images (vor Issue #152) legen Posten ohne Mandant und Person an: Der Abrechnungslauf übergibt mit
``bulk_create`` nur die Anwesenheit. Das betrifft das laufende Image zwischen Migration und Umschalten und jedes Image,
auf das ``deploy.sh rollback`` zurückfällt (Migrationen bleiben dabei eingespielt). Damit sie weiter schreiben können,
legt die Migration auf PostgreSQL einen Trigger an, der beide Spalten vor dem Einfügen aus der Anwesenheit füllt,
wenn sie fehlen. Neue Stände setzen sie selbst; der Trigger ändert dann nichts. Er kann entfallen, sobald kein
Image vor 0.16 mehr Ziel eines Rückfalls ist.

Danach übernimmt die Migration Mandant und Person noch einmal für Posten, die seit 0087 entstanden sind, und macht
beide Spalten zur Pflicht. SQLite (lokale Tests) bekommt keinen Trigger.
"""

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import OuterRef, Subquery

TRIGGER_ANLEGEN = (
    """
    CREATE OR REPLACE FUNCTION session_allowances_mandant_person() RETURNS trigger AS $$
    BEGIN
        IF (NEW.tenant_id IS NULL OR NEW.person_id IS NULL) AND NEW.attendance_id IS NOT NULL THEN
            SELECT COALESCE(NEW.tenant_id, m.tenant_id), COALESCE(NEW.person_id, a.person_id)
              INTO NEW.tenant_id, NEW.person_id
              FROM session_attendances a
              JOIN session_meetings m ON m.id = a.meeting_id
             WHERE a.id = NEW.attendance_id;
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS session_allowances_mandant_person ON session_allowances",
    "CREATE TRIGGER session_allowances_mandant_person BEFORE INSERT ON session_allowances "
    "FOR EACH ROW EXECUTE FUNCTION session_allowances_mandant_person()",
)
TRIGGER_ENTFERNEN = (
    "DROP TRIGGER IF EXISTS session_allowances_mandant_person ON session_allowances",
    "DROP FUNCTION IF EXISTS session_allowances_mandant_person()",
)


def trigger_anlegen(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for befehl in TRIGGER_ANLEGEN:
        schema_editor.execute(befehl)


def trigger_entfernen(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for befehl in TRIGGER_ENTFERNEN:
        schema_editor.execute(befehl)


def mandant_und_person_setzen(apps, schema_editor):
    """Wie 0087, für Posten, die das ältere Image seither ohne Mandant und Person angelegt hat."""
    SessionAllowance = apps.get_model("session", "SessionAllowance")
    SessionAttendance = apps.get_model("session", "SessionAttendance")
    anwesenheit = SessionAttendance.objects.filter(pk=OuterRef("attendance_id"))
    SessionAllowance.objects.filter(tenant__isnull=True, attendance__isnull=False).update(
        tenant_id=Subquery(anwesenheit.values("meeting__tenant_id")[:1]),
        person_id=Subquery(anwesenheit.values("person_id")[:1]),
    )


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0087_entschaedigungsposten_mandant_person"),
    ]

    operations = [
        migrations.RunPython(trigger_anlegen, trigger_entfernen, elidable=False),
        migrations.RunPython(mandant_und_person_setzen, migrations.RunPython.noop, elidable=False),
        migrations.AlterField(
            model_name="sessionallowance",
            name="tenant",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="allowances",
                to="session.sessiontenant",
                verbose_name="Mandant",
            ),
        ),
        migrations.AlterField(
            model_name="sessionallowance",
            name="person",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="allowances",
                to="session.sessionperson",
                verbose_name="Person",
            ),
        ),
    ]
