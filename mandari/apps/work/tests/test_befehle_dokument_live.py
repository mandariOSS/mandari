# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Live-Bearbeitung im Dokumenteditor als Befehl (Issue #1590, ``apps/work/befehle/dokument_live.py``).

Die WebSocket-Verbindung des Editors sichert über ``work.document.save_live``; derselbe Befehl steht über die
Schnittstelle zur Verfügung. Geprüft werden Wirkung (Zustand, Text, Fassungen), Stufe Bearbeiten mit Status-Sperre,
ungültiger Zustand und dass der Consumer den Befehl nutzt.
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import timedelta
from typing import Any, cast

import pytest
from asgiref.sync import async_to_sync
from django.test import Client
from django.utils import timezone

from apps.events.models import IdempotencyKey
from apps.work import befehle
from apps.work.befehle import dokument_live
from apps.work.motions.consumers import DocumentCollaborationConsumer
from apps.work.motions.models import Motion, MotionRevision, content_fingerprint

pytestmark = pytest.mark.django_db

RECHTE = ["motions.view", "motions.edit", "motions.comment"]
ZUSTAND = b"yjs-zustand-" + bytes(range(48))


def _b64(daten: bytes) -> str:
    return base64.b64encode(daten).decode("ascii")


def _api(user: Any, org: Any, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(user)
    return client.post(
        f"/api/mandari/v1/work/{org.slug}/befehle/{dokument_live.LIVE_SICHERN}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


@pytest.fixture
def autorin(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="autorin@example.org")


@pytest.fixture
def dokument(org: Any, autorin: Any) -> Motion:
    motion = Motion.objects.create(organization=org, author=autorin, title="Radweg", visibility="organization")
    cast(Any, motion).set_content_encrypted("<p>Alt</p>")
    motion.save(update_fields=["content_encrypted"])
    return motion


def _text(motion: Motion) -> str:
    return str(cast(Any, Motion.objects.get(pk=motion.pk)).get_content_decrypted())


def test_sichert_zustand_und_text(org: Any, autorin: Any, dokument: Motion) -> None:
    antwort = _api(
        autorin.user,
        org,
        {"document": str(dokument.pk), "state": _b64(ZUSTAND), "content": "<p>Neu<script>x</script></p>"},
    )

    assert antwort.status_code == 201, antwort.content
    assert _text(dokument) == "<p>Neu</p>"
    assert Motion.objects.get(pk=dokument.pk).get_yjs_state() == ZUSTAND
    assert antwort.json()["data"]["content_hash"] == content_fingerprint("<p>Neu</p>")
    # Die erste Änderung legt eine Fassung an, die nächste innerhalb von zehn Minuten nicht
    assert MotionRevision.objects.filter(motion=dokument).count() == 1
    assert _api(autorin.user, org, {"document": str(dokument.pk), "content": "<p>Weiter</p>"}).status_code == 201
    assert _text(dokument) == "<p>Weiter</p>"
    assert MotionRevision.objects.filter(motion=dokument).count() == 1


def test_letzte_verbindung_legt_sofort_eine_fassung_an(org: Any, autorin: Any, dokument: Motion) -> None:
    _api(autorin.user, org, {"document": str(dokument.pk), "content": "<p>Erste</p>"})
    _api(autorin.user, org, {"document": str(dokument.pk), "content": "<p>Zweite</p>"})
    assert MotionRevision.objects.filter(motion=dokument).count() == 1

    assert _api(autorin.user, org, {"document": str(dokument.pk), "final": True}).status_code == 201

    fassungen = list(MotionRevision.objects.filter(motion=dokument).order_by("created_at"))
    assert len(fassungen) == 2
    assert cast(Any, fassungen[-1]).get_content_decrypted() == "<p>Zweite</p>"
    assert fassungen[-1].change_summary == dokument_live.LIVE_FASSUNG
    # Ohne neue Änderung keine weitere Fassung
    _api(autorin.user, org, {"document": str(dokument.pk), "final": True})
    assert MotionRevision.objects.filter(motion=dokument).count() == 2


def test_letzte_verbindung_auch_nach_freigabe_und_ohne_schreibrecht(
    org: Any, autorin: Any, dokument: Motion, make_member: Any
) -> None:
    """``final`` ändert keinen Inhalt: Zugriff genügt, auch wenn das Dokument inzwischen gesperrt ist."""
    _api(autorin.user, org, {"document": str(dokument.pk), "content": "<p>Zur Freigabe</p>"})
    _api(autorin.user, org, {"document": str(dokument.pk), "content": "<p>Freigegeben</p>"})
    Motion.objects.filter(pk=dokument.pk).update(status="submitted")

    assert _api(autorin.user, org, {"document": str(dokument.pk), "final": True}).status_code == 201
    fassungen = MotionRevision.objects.filter(motion=dokument).order_by("created_at")
    assert cast(Any, fassungen.last()).get_content_decrypted() == "<p>Freigegeben</p>"

    lesend = make_member(org, ["motions.view", "motions.view_drafts"], email="lesend@example.org")
    Motion.objects.filter(pk=dokument.pk).update(status="draft")
    _api(autorin.user, org, {"document": str(dokument.pk), "content": "<p>Weiter</p>"})
    assert _api(lesend.user, org, {"document": str(dokument.pk), "final": True}).status_code == 201
    assert cast(Any, MotionRevision.objects.filter(motion=dokument).latest("created_at")).get_content_decrypted() == (
        "<p>Weiter</p>"
    )
    # Inhalt sichert nur, wer bearbeiten darf
    antwort = _api(lesend.user, org, {"document": str(dokument.pk), "content": "<p>X</p>", "final": True})
    assert antwort.status_code == 403


def test_fassung_nach_der_wartezeit(org: Any, autorin: Any, dokument: Motion) -> None:
    _api(autorin.user, org, {"document": str(dokument.pk), "content": "<p>Erste</p>"})
    frueher = timezone.now() - timedelta(seconds=dokument_live.LIVE_FASSUNG_ABSTAND + 1)
    MotionRevision.objects.filter(motion=dokument).update(created_at=frueher)

    _api(autorin.user, org, {"document": str(dokument.pk), "content": "<p>Später</p>"})

    assert MotionRevision.objects.filter(motion=dokument).count() == 2


def test_nur_mit_stufe_bearbeiten(org: Any, dokument: Motion, make_member: Any) -> None:
    lesend = make_member(org, ["motions.view", "motions.view_drafts"], email="lesend@example.org")

    antwort = _api(lesend.user, org, {"document": str(dokument.pk), "state": _b64(ZUSTAND), "content": "<p>X</p>"})

    assert antwort.status_code == 403
    assert _text(dokument) == "<p>Alt</p>" and Motion.objects.get(pk=dokument.pk).get_yjs_state() is None


def test_status_sperre(org: Any, autorin: Any, dokument: Motion) -> None:
    Motion.objects.filter(pk=dokument.pk).update(status="submitted")

    antwort = _api(autorin.user, org, {"document": str(dokument.pk), "content": "<p>Nach der Einreichung</p>"})

    assert antwort.status_code == 403
    assert _text(dokument) == "<p>Alt</p>"


def test_unlesbarer_zustand_422(org: Any, autorin: Any, dokument: Motion) -> None:
    antwort = _api(autorin.user, org, {"document": str(dokument.pk), "state": "kein base64!"})

    assert antwort.status_code == 422
    assert antwort.json()["detail"] == dokument_live.ZUSTAND_UNGUELTIG
    assert antwort.json()["errors"][0]["pointer"] == "/state"


def test_dokument_einer_anderen_organisation_404(dokument: Motion, make_member: Any) -> None:
    from apps.common.tests.factories import OrganizationFactory

    fremd = OrganizationFactory(name="Fraktion B", slug="fraktion-b")  # type: ignore[no-untyped-call]
    admin_b = make_member(fremd, RECHTE, email="b@example.org")

    antwort = _api(admin_b.user, fremd, {"document": str(dokument.pk), "content": "<p>Fremd</p>"})

    assert antwort.status_code == 404
    assert _text(dokument) == "<p>Alt</p>"


def test_freigegeben_fuer_die_schnittstelle_aber_nur_fuer_die_person() -> None:
    from hub.commands import get_dispatcher
    from hub.commands.channel import NUR_PERSON

    assert get_dispatcher().exposure(dokument_live.LIVE_SICHERN, 1) == befehle.FREIGABE
    assert dokument_live.LIVE_SICHERN in NUR_PERSON


# transaction=True: Der Consumer schließt über database_sync_to_async alte Verbindungen
@pytest.mark.django_db(transaction=True)
def test_consumer_sichert_ueber_den_befehl(autorin: Any, dokument: Motion) -> None:
    consumer = DocumentCollaborationConsumer()  # type: ignore[no-untyped-call]
    consumer.document_id = str(dokument.pk)
    consumer.user = autorin.user
    consumer.user_info = {"access_level": "edit"}

    stand = async_to_sync(consumer._persist_yjs_state)(_b64(ZUSTAND), "<p>Live</p>")

    assert stand == content_fingerprint("<p>Live</p>")
    assert _text(dokument) == "<p>Live</p>"
    eintrag = IdempotencyKey.objects.get(label=dokument_live.LIVE_SICHERN)
    assert eintrag.scope == f"org:{dokument.organization_id} user:{autorin.user.pk}"

    # Ein unveränderter Stand geht nicht noch einmal an den Befehl (der Browser sichert alle paar Sekunden)
    assert async_to_sync(consumer._persist_yjs_state)(_b64(ZUSTAND), "<p>Live</p>") == stand
    assert IdempotencyKey.objects.filter(label=dokument_live.LIVE_SICHERN).count() == 1

    # Letzte Verbindung schließt: Fassung über denselben Befehl
    MotionRevision.objects.filter(motion=dokument).delete()
    async_to_sync(consumer._create_disconnect_revision)()
    assert MotionRevision.objects.filter(motion=dokument).count() == 1


@pytest.mark.django_db(transaction=True)
def test_consumer_meldet_abgelehnte_sicherung(autorin: Any, dokument: Motion) -> None:
    """Lehnt der Befehl ab (hier: inzwischen eingereicht), merkt sich die Verbindung das für yjs_save_rejected."""
    consumer = DocumentCollaborationConsumer()  # type: ignore[no-untyped-call]
    consumer.document_id = str(dokument.pk)
    consumer.user = autorin.user
    consumer.user_info = {"access_level": "edit"}
    Motion.objects.filter(pk=dokument.pk).update(status="submitted")

    assert async_to_sync(consumer._persist_yjs_state)(_b64(ZUSTAND), "<p>Zu spät</p>") is None

    assert consumer.sicherung_abgelehnt
    assert _text(dokument) == "<p>Alt</p>"
