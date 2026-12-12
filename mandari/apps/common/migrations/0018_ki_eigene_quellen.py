# Wissensbasis der Fraktion (Issue #1488, Schritt 4): Betreiber lässt eigene Quellen der Organisationen zu

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("common", "0017_ki_credits_modellstufen"),
    ]

    operations = [
        migrations.AddField(
            model_name="aisettings",
            name="work_eigene_quellen",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text=(
                    "Abschnitte aus Ordnern, die eine Organisation ausdrücklich als Quelle für Entwürfe freigibt, gehen "
                    "mit an den KI-Dienst für Work (Antwortentwurf, Fragen an die Ratsdaten, Schreibhilfe). Nur "
                    "einschalten, wenn der Anbieter oben für Inhalte der Organisationen zugelassen ist (Verarbeitung in "
                    "Europa, Vertrag zur Auftragsverarbeitung). Organisationen mit eigenem Schlüssel entscheiden selbst."
                ),
                verbose_name="Eigene Quellen der Organisationen zulassen",
            ),
        ),
    ]
