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
from django.db.models import Q

# Wie insight_core.models.withdrawn_q zum Stand dieser Migration: zurückgenommen ist, was gelöscht ist und aus
# mandari Session stammt oder einen Grund der Rücknahme trägt. Hier festgeschrieben, damit die Migration nicht vom
# späteren Code abhängt.
SESSION_MARKER = ("/session/", "/api/oparl/")
RUECKNAHME_GRUENDE = ("zurueckgenommen", "nichtoeffentlich", "datenschutz")


def _zurueckgenommen(prefix=""):
    feld = f"{prefix}__" if prefix else ""
    session = Q()
    for marker in SESSION_MARKER:
        session &= Q(**{f"{feld}external_id__contains": marker})
    return Q(**{f"{feld}deleted": True}) & (session | Q(**{f"{feld}deletion_reason__in": RUECKNAHME_GRUENDE}))


def _genannte_beratung(roh):
    """Beratung, die der TOP selbst nennt (``AgendaItem.consultation``: Adresse oder Objekt mit ``id``)."""
    wert = roh.get("consultation") if isinstance(roh, dict) else None
    if isinstance(wert, dict):
        wert = wert.get("id")
    return wert if isinstance(wert, str) and wert else None


def an_der_vorlage_teilen(apps, schema_editor):
    """
    Teilt Anlagen, deren TOP eine Vorlage berät, nach denselben Regeln wie die Anzeige
    (``hub.ris.selectors.agenda_items_of_papers_q``): Beratung unter dem TOP aus dessen Quelle (oder ohne Kommune),
    als Rückfall die Beratung, die der TOP selbst nennt (SD.NET, #1523); zurückgenommene Beratungen und Vorlagen zählen
    nicht.
    """
    anlagen = apps.get_model("work", "AgendaSupplementaryDocument")
    beratungen_modell = apps.get_model("insight_core", "OParlConsultation")
    kandidaten = list(
        anlagen.objects.filter(share_across_committees=False, agenda_item__isnull=False).values_list(
            "id", "agenda_item__external_id", "agenda_item__meeting__body__source_id", "agenda_item__raw_json"
        )
    )
    if not kandidaten:
        return
    beratungen = (
        beratungen_modell.objects.filter(paper__isnull=False)
        .exclude(_zurueckgenommen())
        .exclude(_zurueckgenommen("paper"))
    )
    kennungen = {kennung for _pk, kennung, _quelle, _roh in kandidaten if kennung}
    unter_top = set(
        beratungen.filter(agenda_item_external_id__in=kennungen).values_list(
            "agenda_item_external_id", "body__source_id"
        )
    )
    refs = {ref for _pk, _kennung, _quelle, roh in kandidaten if (ref := _genannte_beratung(roh))}
    genannt = set(
        beratungen.filter(external_id__in=refs, agenda_item_external_id__isnull=True, deleted=False).values_list(
            "external_id", "body__source_id"
        )
    )

    teilen = []
    for pk, kennung, quelle, roh in kandidaten:
        ref = _genannte_beratung(roh)
        if (
            (kennung, quelle) in unter_top
            or (kennung, None) in unter_top
            or (ref is not None and ((ref, quelle) in genannt or (ref, None) in genannt))
        ):
            teilen.append(pk)
    anlagen.objects.filter(pk__in=teilen).update(share_across_committees=True)


class Migration(migrations.Migration):
    dependencies = [
        ("work", "0122_letzter_rueckmeldestand"),
        ("insight_core", "0081_kontaktanfrage_ticket_als_kennung"),
    ]

    operations = [
        migrations.RunPython(an_der_vorlage_teilen, migrations.RunPython.noop),
    ]
