import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    """Rundmail an alle Konten (Issue #1935): angestoßen vom System des Betreibers, Versand über den Postausgang."""

    dependencies = [
        ("accounts", "0017_webauthn_anmeldung_ohne_passwort"),
    ]

    operations = [
        migrations.CreateModel(
            name="Rundmail",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                (
                    "ref",
                    models.CharField(max_length=64, unique=True, verbose_name="Kennung im aufrufenden System"),
                ),
                (
                    "kategorie",
                    models.CharField(
                        choices=[
                            ("sicherheit", "Sicherheitshinweis"),
                            ("betrieb", "Betriebsmitteilung"),
                            ("information", "Wichtige Information"),
                            ("konto", "Mitteilung zum Konto"),
                        ],
                        max_length=20,
                        verbose_name="Art",
                    ),
                ),
                ("betreff", models.CharField(max_length=200, verbose_name="Betreff")),
                ("text", models.TextField(verbose_name="Text")),
                ("html", models.TextField(verbose_name="HTML")),
                ("antwort_an", models.EmailField(blank=True, max_length=254, verbose_name="Antwort an")),
                ("angefordert_von", models.CharField(blank=True, max_length=200, verbose_name="Angefordert von")),
                (
                    "status",
                    models.CharField(
                        choices=[("laeuft", "Wird eingereiht"), ("eingereiht", "Eingereiht")],
                        default="laeuft",
                        max_length=20,
                        verbose_name="Status",
                    ),
                ),
                ("empfaenger_anzahl", models.PositiveIntegerField(default=0, verbose_name="Empfänger beim Anlegen")),
                ("eingereiht_anzahl", models.PositiveIntegerField(default=0, verbose_name="Eingereiht")),
                ("uebersprungen_anzahl", models.PositiveIntegerField(default=0, verbose_name="Übersprungen")),
                ("erstellt_am", models.DateTimeField(auto_now_add=True, verbose_name="Angelegt am")),
                ("eingereiht_am", models.DateTimeField(blank=True, null=True, verbose_name="Eingereiht am")),
            ],
            options={
                "verbose_name": "Rundmail",
                "verbose_name_plural": "Rundmails",
                "ordering": ["-erstellt_am"],
            },
        ),
    ]
