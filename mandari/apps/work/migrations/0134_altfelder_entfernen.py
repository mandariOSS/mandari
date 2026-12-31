# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Altfelder und Altmodelle der Fraktionsarbeit entfernen (Issue #481), in zwei Stufen.

Gelöscht wird, was der Code seit work/0064 (v0.12.0) nicht mehr kennt: die Spalte ``target_meeting`` am Dokument.

Nur aus dem Modellstand verschwindet, was der Code erst mit diesem Release nicht mehr nutzt. Tabelle und Spalten
bleiben, damit das vorherige Image nach einem Rückfall ohne Rückbau der Migration läuft; das folgende Release löscht
sie nach demselben Muster (``apps.common.migration_rueckbau``):

- ``AgendaItemNote.migrated_to_paper_comment``: Die markierten Notizen hat work/0061 gelöscht, die Spalte ist leer.
- ``FactionAgendaItem.has_decision``/``votes_*``: Kopie des Abstimmungsergebnisses, maßgeblich ist ``FactionDecision``.
  Sie erhalten einen Datenbank-Standardwert, damit neue TOPs ohne diese Spalten entstehen können.
  ``decision_encrypted`` wurde nie beschrieben.
- ``MotionShare.role``/``organization``/``party_group``/``body``: nie angeboten, Freigaben gelten einzelnen Personen.
- ``TaskComment``: work/0027 hat jeden Kommentar in den Verlauf der Aufgabe übernommen, seitdem schreibt der Code nur
  noch dort. Dabei bekamen die Einträge den Zeitpunkt der Migration (``auto_now_add``); diese Migration trägt den
  ursprünglichen Zeitpunkt nach, ergänzt Kommentare ohne Gegenstück und löscht erst dann die Originale. Als Gegenstück
  zählt nur ein Eintrag aus der Zeit bis work/0027, nicht ein späterer mit demselben Text. Bleiben können sie nicht: Ohne Modell nähme das Löschen einer Aufgabe sie nicht mehr mit, ein Löschwunsch bliebe unvollständig. Die
  Fremdschlüssel entfallen, weil Django die Tabelle nicht mehr kennt und PostgreSQL sonst etwa ``TRUNCATE`` der
  Aufgaben ablehnt.
"""

from typing import Any

import django.db.models.deletion
from django.db import migrations, models
from django.db.migrations.recorder import MigrationRecorder

from apps.common.feldverschluesselung import verschluesseln
from apps.common.migration_rueckbau import RemoveFieldFallsVorhanden


def alte_kommentare_abloesen(apps: Any, schema_editor: Any) -> None:
    alias = schema_editor.connection.alias
    kommentare = apps.get_model("work", "TaskComment").objects.using(alias)
    verlauf = apps.get_model("work", "TaskActivity").objects.using(alias)

    uebernommen_bis = (
        MigrationRecorder.Migration.objects.using(alias)
        .filter(app="work", name="0027_migrate_comments_to_activities")
        .values_list("applied", flat=True)
        .first()
    )

    vergeben: set[Any] = set()
    for kommentar in kommentare.select_related("task__organization").order_by("created_at", "pk"):
        # Verglichen wird nach dem Laden: Der Geheimtext desselben Inhalts ist in jeder Zeile ein anderer
        kopie = next(
            (
                eintrag
                for eintrag in verlauf.filter(
                    task_id=kommentar.task_id,
                    actor_id=kommentar.author_id,
                    activity_type="comment",
                    created_at__range=(kommentar.created_at, uebernommen_bis),
                ).order_by("created_at", "pk")
                if eintrag.pk not in vergeben and eintrag.content == kommentar.content
            ),
            None,
        )
        if kopie is None:
            kopie = verlauf.create(
                task_id=kommentar.task_id,
                actor_id=kommentar.author_id,
                activity_type="comment",
                content=verschluesseln(kommentar.task.organization, "work.TaskActivity.content", kommentar.content),
            )
        vergeben.add(kopie.pk)
        verlauf.filter(pk=kopie.pk).update(created_at=kommentar.created_at)
    kommentare.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0133_rueckmeldung_bearbeitung"),
    ]

    operations = [
        # Dokument: Spalte „Zielsitzung“ löschen
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="motion",
                    name="target_meeting",
                    field=models.ForeignKey(
                        blank=True,
                        help_text="Sitzung, in der dieser Antrag behandelt werden soll",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="proposed_motions",
                        to="work.factionmeeting",
                        verbose_name="Ziel-Sitzung",
                    ),
                ),
            ],
            database_operations=[],
        ),
        RemoveFieldFallsVorhanden(model_name="motion", name="target_meeting"),
        # TOP der Fraktionssitzung: Kopie des Abstimmungsergebnisses
        migrations.AlterField(
            model_name="factionagendaitem",
            name="has_decision",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Beschluss gefasst"),
        ),
        migrations.AlterField(
            model_name="factionagendaitem",
            name="votes_for",
            field=models.PositiveIntegerField(db_default=0, default=0, verbose_name="Ja-Stimmen"),
        ),
        migrations.AlterField(
            model_name="factionagendaitem",
            name="votes_against",
            field=models.PositiveIntegerField(db_default=0, default=0, verbose_name="Nein-Stimmen"),
        ),
        migrations.AlterField(
            model_name="factionagendaitem",
            name="votes_abstain",
            field=models.PositiveIntegerField(db_default=0, default=0, verbose_name="Enthaltungen"),
        ),
        # Aufgabenkommentar: Zeitpunkt in den Verlauf übernehmen, Originale löschen, Verweise lösen
        migrations.RunPython(alte_kommentare_abloesen, migrations.RunPython.noop, elidable=True),
        migrations.AlterField(
            model_name="taskcomment",
            name="task",
            field=models.ForeignKey(
                db_constraint=False,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="comments",
                to="work.task",
                verbose_name="Aufgabe",
            ),
        ),
        migrations.AlterField(
            model_name="taskcomment",
            name="author",
            field=models.ForeignKey(
                blank=True,
                db_constraint=False,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="task_comments",
                to="tenants.membership",
                verbose_name="Autor",
            ),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(model_name="factionagendaitem", name="has_decision"),
                migrations.RemoveField(model_name="factionagendaitem", name="votes_for"),
                migrations.RemoveField(model_name="factionagendaitem", name="votes_against"),
                migrations.RemoveField(model_name="factionagendaitem", name="votes_abstain"),
                migrations.RemoveField(model_name="factionagendaitem", name="decision_encrypted"),
                migrations.RemoveField(model_name="agendaitemnote", name="migrated_to_paper_comment"),
                migrations.RemoveField(model_name="motionshare", name="role"),
                migrations.RemoveField(model_name="motionshare", name="organization"),
                migrations.RemoveField(model_name="motionshare", name="party_group"),
                migrations.RemoveField(model_name="motionshare", name="body"),
                migrations.DeleteModel(name="TaskComment"),
            ],
            database_operations=[],
        ),
        # Nur noch Einzelpersonen; ändert keine Spalte
        migrations.AlterField(
            model_name="motionshare",
            name="scope",
            field=models.CharField(choices=[("user", "Einzelner Benutzer")], max_length=20, verbose_name="Bereich"),
        ),
    ]
