# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Löschlauf nach der Frist für nichtöffentliche Inhalte (``np_content_years``).

- Geleert werden neben dem allgemeinen NÖ-Teil der Niederschrift auch NÖ-Protokolltext und NÖ-Beschlusstext je TOP
  sowie Grund und nichtöffentliche Werte der Berichtigungen, auch bei genehmigter Niederschrift.
- Die Niederschrift selbst (öffentliche Felder, Ergebnisse) und die übrigen Werte der Berichtigungen bleiben.
- Zählung und Probelauf erfassen auch eine Sitzung, die nur NÖ-Texte an TOPs hat; ein zweiter Lauf findet nichts mehr.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, cast

import pytest
from django.utils import timezone

from apps.common.feldverschluesselung import pks_wo
from apps.session.models import SessionAgendaItem, SessionAuditLog, SessionProtocol, SessionProtocolCorrection
from apps.session.services import privacy_service
from apps.session.tests._niederschrift import Welt, welt

pytestmark = pytest.mark.django_db


def _spaeter() -> Any:
    """Zeitpunkt des Laufs: weit nach der Sitzung, damit die Frist von einem Jahr abgelaufen ist."""
    return timezone.now() + timedelta(days=800)


def _frist(w: Welt) -> None:
    w.tenant.settings = {"privacy": {"np_content_years": 1}}
    w.tenant.save()


def _berichtigung(w: Welt) -> SessionProtocolCorrection:
    berichtigung = SessionProtocolCorrection(
        protocol=w.protokoll,
        target=SessionProtocolCorrection.TARGET_ITEM,
        agenda_item=w.top_noe,
        is_public=False,
        status=SessionProtocolCorrection.STATUS_APPLIED,
    )
    cast(Any, berichtigung).set_reason_encrypted("GEHEIMGRUND Schreibfehler")
    payload = {
        "alt": {"protocol_note_encrypted": "GEHEIMVERSCHL alt", "votes_yes": 2},
        "neu": {"protocol_note_encrypted": "GEHEIMVERSCHL neu", "votes_yes": 3},
        "stimmen": {"alt": {}, "neu": {}},
    }
    cast(Any, berichtigung).set_payload_encrypted(json.dumps(payload))
    berichtigung.save()
    return berichtigung


def test_loeschlauf_leert_noe_texte_der_tops_und_berichtigungen() -> None:
    w = welt(status="review")
    top = SessionAgendaItem.objects.get(pk=w.top_noe.pk)
    cast(Any, top).set_resolution_text_encrypted("GEHEIMBESCHLUSS nichtöffentlich")
    top.save()
    berichtigung = _berichtigung(w)
    # Genehmigt: Die fristgerechte Löschung gilt auch für gesperrte Niederschriften
    SessionProtocol.objects.filter(pk=w.protokoll.pk).update(status="approved")
    _frist(w)

    stats = privacy_service.run_privacy_purge(w.tenant, now=_spaeter())

    assert stats["np_meetings_cleared"] == 1
    top = SessionAgendaItem.objects.get(pk=w.top_noe.pk)
    assert cast(Any, top).get_protocol_note_decrypted() == ""
    assert cast(Any, top).get_resolution_text_decrypted() == ""
    # Die Niederschrift selbst bleibt
    assert top.protocol_note == "GEHEIMNOTIZ" and top.vote_result == "approved"
    berichtigung = SessionProtocolCorrection.objects.get(pk=berichtigung.pk)
    assert cast(Any, berichtigung).get_reason_decrypted() == ""
    payload = json.loads(cast(Any, berichtigung).get_payload_decrypted())
    assert payload["alt"] == {"votes_yes": 2} and payload["neu"] == {"votes_yes": 3}
    eintrag = SessionAuditLog.objects.get(
        pk__in=pks_wo(
            SessionAuditLog.objects.filter(tenant=w.tenant, object_id=w.sitzung.pk),
            "changes",
            lambda c: isinstance(c, dict) and "dsgvo_geloescht" in c,
        )
    )
    assert "NÖ-Texte der Tagesordnungspunkte" in eintrag.changes["dsgvo_geloescht"]
    assert "NÖ-Angaben der Berichtigungen" in eintrag.changes["dsgvo_geloescht"]
    # Ein weiterer Lauf findet nichts mehr
    assert privacy_service.run_privacy_purge(w.tenant, now=_spaeter(), dry_run=True)["np_meetings_cleared"] == 0


def test_sitzung_nur_mit_noe_texten_der_tops_zaehlt_und_probelauf_aendert_nichts() -> None:
    w = welt(status="review")
    # Kein allgemeiner NÖ-Teil, keine Notizen: nur der NÖ-Protokolltext am TOP
    SessionProtocol.objects.filter(pk=w.protokoll.pk).update(content_encrypted=None)
    _frist(w)

    probe = privacy_service.run_privacy_purge(w.tenant, now=_spaeter(), dry_run=True)

    assert probe["np_meetings_cleared"] == 1
    top = SessionAgendaItem.objects.get(pk=w.top_noe.pk)
    assert cast(Any, top).get_protocol_note_decrypted() == "GEHEIMVERSCHL Wortbeitrag"

    assert privacy_service.run_privacy_purge(w.tenant, now=_spaeter())["np_meetings_cleared"] == 1
    top = SessionAgendaItem.objects.get(pk=w.top_noe.pk)
    assert cast(Any, top).get_protocol_note_decrypted() == ""
