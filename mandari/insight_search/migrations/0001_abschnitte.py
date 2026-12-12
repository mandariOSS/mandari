# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abschnitte der Vektorsuche (Issue #1694).

Legt die Tabelle ``suche_abschnitt`` an und, wenn PostgreSQL die Erweiterung ``vector`` (pgvector) anbietet, die
Erweiterung, die Spalte ``vektor`` und ihren Index (``insight_search.vektor.speicher.einrichten``). Wie
``common.0012`` scheitert die Migration nie an der Erweiterung: Fehlt sie oder darf die Datenbankrolle sie nicht
anlegen, bleibt es bei einer Warnung, und die Suche bleibt bei Wörtern. ``manage.py vektorindex einrichten`` holt die
Schritte nach, sobald die Erweiterung da ist (Image ``deploy/postgres``).

Rückwärts entfällt die Tabelle samt Spalte; die Erweiterung bleibt.
"""

import logging

from django.db import DatabaseError, migrations, models, transaction

logger = logging.getLogger(__name__)


def vektor_einrichten(apps, schema_editor):
    verbindung = schema_editor.connection
    if verbindung.vendor != "postgresql":
        return
    from insight_search.vektor import speicher

    try:
        with transaction.atomic(using=verbindung.alias), verbindung.cursor() as cursor:
            schritte = speicher.einrichten(cursor)
    except DatabaseError as fehler:
        logger.warning(
            "Vektorsuche nicht eingerichtet (%s); ein Superuser kann CREATE EXTENSION vector anlegen, danach "
            "manage.py vektorindex einrichten (DEPLOYMENT.md, „Vektorsuche“)",
            type(getattr(fehler, "__cause__", None) or fehler).__name__,
        )
        return
    if not schritte:
        logger.warning(
            "pgvector ist auf diesem PostgreSQL-Server nicht verfügbar; die Suche bleibt bei Wörtern "
            "(DEPLOYMENT.md, „Vektorsuche“)"
        )


class Migration(migrations.Migration):
    initial = True

    dependencies: list[tuple[str, str]] = []

    operations = [
        migrations.CreateModel(
            name="Abschnitt",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("art", models.CharField(max_length=16, verbose_name="Art")),
                ("objekt_id", models.UUIDField(verbose_name="Objekt")),
                ("nummer", models.PositiveIntegerField(verbose_name="Nummer im Objekt")),
                ("vorgang_id", models.UUIDField(blank=True, null=True, verbose_name="Vorgang")),
                ("sitzung_id", models.UUIDField(blank=True, null=True, verbose_name="Sitzung")),
                ("body_id", models.UUIDField(blank=True, null=True, verbose_name="Kommune")),
                ("organisation_id", models.UUIDField(blank=True, null=True, verbose_name="Organisation")),
                (
                    "sichtbarkeit",
                    models.CharField(
                        choices=[("oeffentlich", "öffentlich"), ("organisation", "nur die Organisation")],
                        default="oeffentlich",
                        max_length=16,
                        verbose_name="Sichtbarkeit",
                    ),
                ),
                ("anfang", models.PositiveIntegerField(default=0, verbose_name="Anfang im Quelltext")),
                ("ende", models.PositiveIntegerField(default=0, verbose_name="Ende im Quelltext")),
                ("datum", models.DateField(blank=True, null=True, verbose_name="Datum")),
                ("pruefsumme", models.BinaryField(max_length=16, verbose_name="Prüfsumme")),
                (
                    "modell",
                    models.CharField(blank=True, default="", max_length=64, verbose_name="Einbettungsmodell"),
                ),
                ("aktualisiert", models.DateTimeField(auto_now=True, verbose_name="Aktualisiert")),
            ],
            options={
                "verbose_name": "Abschnitt der Vektorsuche",
                "verbose_name_plural": "Abschnitte der Vektorsuche",
                "db_table": "suche_abschnitt",
                "indexes": [
                    models.Index(fields=["vorgang_id"], name="suche_abschnitt_vorgang"),
                    models.Index(fields=["body_id", "sichtbarkeit"], name="suche_abschnitt_kommune"),
                    models.Index(fields=["organisation_id"], name="suche_abschnitt_organisation"),
                    models.Index(
                        condition=models.Q(("modell", "")), fields=["id"], name="suche_abschnitt_ausstehend"
                    ),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("art", "objekt_id", "nummer"), name="suche_abschnitt_eindeutig"
                    )
                ],
            },
        ),
        migrations.RunPython(vektor_einrichten, migrations.RunPython.noop, elidable=False),
    ]
