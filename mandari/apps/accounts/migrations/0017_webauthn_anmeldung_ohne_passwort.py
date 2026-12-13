from django.db import migrations, models


class Migration(migrations.Migration):
    """Passkeys als erster Anmeldeschritt (Issue #1923): Merkmal je Schlüssel, ob er ohne Passwort anmeldet."""

    dependencies = [
        ("accounts", "0016_konto_personenschluessel"),
    ]

    operations = [
        migrations.AddField(
            model_name="webauthncredential",
            name="standalone_login",
            field=models.BooleanField(blank=True, null=True, verbose_name="Anmeldung ohne Passwort"),
        ),
    ]
