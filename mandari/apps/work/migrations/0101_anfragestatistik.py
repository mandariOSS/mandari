# Auswertung der Antwortentwürfe (Issue #1488, Schritt 6): je Organisation, Monat und Art, ohne Personenbezug

import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0034_ki_credits_monat"),
        ("work", "0100_ordner_ki_quelle"),
    ]

    operations = [
        migrations.CreateModel(
            name="AnfrageStatistik",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("monat", models.DateField(help_text="Erster Tag des Monats", verbose_name="Monat")),
                ("art", models.CharField(max_length=20, verbose_name="Art der Anfrage")),
                ("anzahl", models.PositiveIntegerField(default=0, verbose_name="Entwürfe")),
                (
                    "mit_offenen_punkten",
                    models.PositiveIntegerField(default=0, verbose_name="Entwürfe mit offenen Punkten"),
                ),
                ("themen", models.JSONField(blank=True, default=dict, verbose_name="Themen")),
                (
                    "themen_offen",
                    models.JSONField(blank=True, default=dict, verbose_name="Themen mit offenen Punkten"),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="anfrage_statistik",
                        to="tenants.organization",
                        verbose_name="Organisation",
                    ),
                ),
            ],
            options={
                "verbose_name": "Auswertung der Anfragen",
                "verbose_name_plural": "Auswertungen der Anfragen",
                "ordering": ["-monat", "art"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "monat", "art"), name="work_anfragestatistik_eine_je_monat"
                    )
                ],
            },
        ),
    ]
