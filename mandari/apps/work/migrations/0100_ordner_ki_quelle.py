# Wissensbasis der Fraktion (Issue #1488, Schritt 4): Ordner als Quelle für KI-Entwürfe freigeben

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0099_position_andere_freitext"),
    ]

    operations = [
        migrations.AddField(
            model_name="documentfolder",
            name="ki_quelle",
            field=models.BooleanField(
                db_default=False, default=False, editable=False, verbose_name="Als Quelle für Entwürfe freigegeben"
            ),
        ),
    ]
