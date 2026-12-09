# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anlagen der Sitzungsvorbereitung an TOPs mit Vorlage als geteilt kennzeichnen (Issue #1875).

Bisher teilte eine Anlage nur, wer beim Hochladen „An der Vorlage speichern“ ankreuzte; der Haken war aus, deshalb
fehlten fast alle Anlagen in den anderen Gremien, die dieselbe Vorlage beraten (Produktion 09.12.2026: 35 von 38
Dateien). Seit #1875 gilt jede Anlage an einem TOP mit Vorlage für die Vorlage, der Haken entfällt; sichtbar wird sie
über die Vorlagen ihres Ursprungs-TOPs (``AgendaSupplementaryDocument.geteilt_zu_vorlagen_q``), nur innerhalb der
eigenen Organisation. Diese Migration gleicht ``share_across_committees`` daran an, damit Hinweis und Schnittstelle
(„an der Vorlage, in allen beratenden Gremien sichtbar“) für ältere Anlagen dasselbe sagen.

Nur Daten, kein Schema: Der Code des Vorgängers liest das Feld schon. Rückwärts bleibt der Stand.
"""

from django.db import migrations


def an_der_vorlage_teilen(apps, schema_editor):
    anlagen = apps.get_model("work", "AgendaSupplementaryDocument")
    beratungen = apps.get_model("insight_core", "OParlConsultation")
    tops_mit_vorlage = beratungen.objects.filter(paper__isnull=False).values("agenda_item_external_id")
    anlagen.objects.filter(share_across_committees=False, agenda_item__external_id__in=tops_mit_vorlage).update(
        share_across_committees=True
    )


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0122_letzter_rueckmeldestand"),
        ("insight_core", "0081_kontaktanfrage_ticket_als_kennung"),
    ]

    operations = [
        migrations.RunPython(an_der_vorlage_teilen, migrations.RunPython.noop),
    ]
