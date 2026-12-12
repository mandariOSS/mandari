# Frühere Fassungen einer Anlage aus nichtöffentlicher Zeit (Sicherheitsaudit): Stand beim Ablösen festhalten

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("session", "0093_ablage_uebergaben"),
    ]

    operations = [
        migrations.AddField(
            model_name="sessionfileversion",
            name="vorgaenger_nichtoeffentlich",
            field=models.BooleanField(
                blank=True, editable=False, null=True, verbose_name="Vorige Fassung nichtöffentlich abgelöst"
            ),
        ),
    ]
