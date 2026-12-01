# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Smoke-Test: Echtzeit-Kollaboration (Yjs/Channels) + KI-Chat mit Admin-Modellen und Limits.

Läuft gegen eine frische SQLite-Instanz (Channels: InMemory-Layer):
    python scripts/smoke_collab_ai.py

Prüft:
- DocumentCollaborationConsumer: Verbinden mit Zugriff ok / ohne Zugriff abgelehnt (4403)
- yjs_save mit HTML → Motion.content_encrypted aktualisiert + Revision (gedrosselt, 10 Min)
- Disconnect des letzten Teilnehmers → Snapshot-Revision (inhaltsgleiche werden übersprungen)
- Revision-Restore → yjs_document geleert + reload-Broadcast an verbundene Clients
- AISettings (Admin-Singleton): verschlüsselter API-Key, Auflösung über die zentrale KI-Konfiguration,
  OpenAI-kompatibler HTTP-Pfad an einen freigegebenen Host, gesperrter Host ohne Aufruf (Issue #950;
  Mock via unittest.mock auf httpx)
- Verbrauchsbuchung (OrganizationAITokenUsage) + KI-Credits (Issue #1641): aufgebraucht, abgeschaltet
  (Org-Override, 0 = deaktiviert, leer = Default aus AISettings)
- Chat sendet Dokumentkontext mit (Payload-Assert)
- KI-Panel: Kontingentanzeige im HTML, "nicht konfiguriert"-Pfad ohne Key
- Editor-Seite 200, Collab-Init im Template statt Solo-Schalter, Bundle-Funktionen
"""

import asyncio
import base64
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

# Windows-Konsole (cp1252) verträgt keine Pfeile/Umlaute in den Checknamen
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# --- Umgebung VOR django.setup() konfigurieren -------------------------------
PROJECT_DIR = Path(__file__).resolve().parent.parent / "mandari"
sys.path.insert(0, str(PROJECT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

_tmp_dir = Path(tempfile.mkdtemp(prefix="mandari_smoke_collab_ai_"))
_db_path = _tmp_dir / "smoke.sqlite3"
os.environ["DJANGO_SETTINGS_MODULE"] = "mandari.settings"
os.environ["DEBUG"] = "true"
os.environ["DATABASE_URL"] = f"sqlite:///{_db_path.as_posix()}"
os.environ["ENCRYPTION_MASTER_KEY"] = base64.b64encode(secrets.token_bytes(32)).decode()
os.environ["ELASTICSEARCH_AUTO_INDEX"] = "False"
os.environ["MANDARI_SYNC_WATCHDOG"] = "0"  # DB-Schreiber-Thread stoert SQLite-Migrationen
os.environ["EMAIL_BACKEND"] = "django.core.mail.backends.locmem.EmailBackend"
os.environ["ALLOWED_HOSTS"] = "testserver,localhost"
# Channels: InMemory-Layer statt Redis (REDIS_URL="" → InMemoryChannelLayer)
os.environ["REDIS_URL"] = ""
# Die Positivliste der KI-Hosts hat keinen Standard (leer = jeder KI-Aufruf gesperrt, Issue #950): Der Smoke-Test
# gibt den Host der Vorlage, die er prüft, ausdrücklich frei.
os.environ["KI_ERLAUBTE_HOSTS"] = "api.openai-compat.model-serving.eu01.onstackit.cloud"

# Sync-Watchdog (insight_sync.apps) nicht starten (erkennt Management-Commands
# an sys.argv — entsprechend tarnen).
sys.argv = ["manage.py", "smoke_collab_ai"]

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

settings.MEDIA_ROOT = str(_tmp_dir / "media")

from django.core.cache import cache  # noqa: E402
from django.test import Client  # noqa: E402
from django.test.utils import setup_test_environment  # noqa: E402

setup_test_environment()
from _smoke_assets import editor_quelltext  # noqa: E402
from _smoke_db import prepare_database  # noqa: E402

prepare_database(PROJECT_DIR)

from apps.accounts.models import User  # noqa: E402
from apps.common.ki_anbieter import endpunkt_fuer_work  # noqa: E402
from apps.common.models import AISettings  # noqa: E402
from apps.tenants.models import Membership, Organization, Role  # noqa: E402
from apps.work.motions.consumers import DocumentCollaborationConsumer  # noqa: E402
from apps.work.motions.models import Motion, MotionRevision, OrganizationAITokenUsage  # noqa: E402
from apps.work.motions.services import MotionAIService  # noqa: E402
from channels.db import database_sync_to_async  # noqa: E402
from channels.testing import WebsocketCommunicator  # noqa: E402

PASS = 0
FAIL = 0


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


print("=== Setup ===")
org = Organization.objects.create(name="Fraktion A", slug="fraktion-a")
role = Role.objects.filter(organization=org, is_admin=True).first()
if role is None:
    role = Role.objects.create(organization=org, name="Administrator", is_admin=True)
user = User.objects.create_user(email="autor@example.org", password="test1234!")
membership = Membership.objects.create(user=user, organization=org)
membership.roles.add(role)

# Nutzer OHNE Mitgliedschaft (Zugriff muss abgelehnt werden)
outsider = User.objects.create_user(email="fremd@example.org", password="test1234!")

client = Client()
client.force_login(user)

DOCS = f"/work/{org.slug}/documents"

motion = Motion.objects.create(
    organization=org,
    author=membership,
    title="Kollaborations-Dokument",
    responsible=membership,
)
# Enthält einen manuellen Seitenumbruch (Etappe-3-Node) — Kollab-Init damit testen
INITIAL_CONTENT = '<p>Erster Absatz</p><div data-page-break="true" class="page-break"></div><p>Zweite Seite</p>'
motion.set_content_encrypted(INITIAL_CONTENT)
motion.save()


# =============================================================================
# 1. Editor-Seite: Kollaboration aktiv statt Solo-Schalter
# =============================================================================
print("=== 1. Editor: Collab-Init statt Solo-Schalter ===")
resp = client.get(f"{DOCS}/{motion.id}/")
check("Editor-Seite 200", resp.status_code == 200, f"got {resp.status_code}")
html = resp.content.decode()
# Quelltext statt gebautes Modul: Das Ergebnis ist minifiziert, dort sind
# Bezeichner umbenannt (Issue #249).
bundle = editor_quelltext(PROJECT_DIR)

check("Collab-Init im Modul (_initCollabEditor)", "_initCollabEditor(" in bundle)
check("Kein Solo-Zwangsschalter mehr", "force solo mode" not in html)
check("createCollaborativeEditor wird genutzt", "createCollaborativeEditor" in bundle)
check("Solo-Fallback vorhanden (_switchToSoloMode)", "_switchToSoloMode(" in bundle)
check("Presence-Anzeige (collabUsers)", "collabUsers" in html)
check("WebSocket-URL /ws/documents/", "/ws/documents/" in bundle)
check("Seitenumbruch im Initial-Content", "data-page-break" in html)

check("Bundle: createCollaborativeEditor exportiert", "createCollaborativeEditor" in bundle)
check("Bundle: yjs_save sendet HTML mit (getHtml)", "getHtml" in bundle)
check("Bundle: reload-Handling (onReloadRequired)", "onReloadRequired" in bundle)
check("Bundle: PageBreak-Node registriert (pageBreak)", "pageBreak" in bundle)

# KI ist noch nicht konfiguriert → "nicht eingerichtet"-Pfad
check("KI-Panel: 'nicht eingerichtet' ohne Key", "noch nicht eingerichtet" in html)


# =============================================================================
# 2. Channels-Consumer: Zugriff, yjs_save, Revisionen, Restore-Broadcast
# =============================================================================
print("=== 2. Kollaborations-Consumer ===")


def _make_communicator(as_user):
    communicator = WebsocketCommunicator(
        DocumentCollaborationConsumer.as_asgi(),
        f"/ws/documents/{motion.id}/",
    )
    communicator.scope["user"] = as_user
    communicator.scope["url_route"] = {"kwargs": {"document_id": str(motion.id)}}
    return communicator


@database_sync_to_async
def _get_motion_state():
    m = Motion.objects.get(id=motion.id)
    return {
        "content": m.get_content_decrypted(),
        "yjs": m.get_yjs_state(),
        "revisions": list(
            MotionRevision.objects.filter(motion=m).order_by("version").values_list("version", "change_summary")
        ),
    }


@database_sync_to_async
def _restore_revision(revision_version):
    rev = MotionRevision.objects.get(motion_id=motion.id, version=revision_version)
    response = client.post(f"{DOCS}/{motion.id}/revisions/{rev.id}/restore/")
    return response.status_code, response.json()


async def _wait_for(predicate_coro, timeout=5.0):
    """DB-Zustand pollen, bis Bedingung erfüllt oder Timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = await _get_motion_state()
        if predicate_coro(state):
            return state
    return await _get_motion_state()


async def run_collab_tests():
    results = []

    # 2a. Ohne Mitgliedschaft → abgelehnt
    comm_out = _make_communicator(outsider)
    connected, _ = await comm_out.connect(timeout=5)
    results.append(("Verbindung ohne Zugriff abgelehnt", connected is False, f"connected={connected}"))
    await comm_out.disconnect()

    # 2b. Autor verbindet sich → connected + yjs_state(null)
    comm = _make_communicator(user)
    connected, _ = await comm.connect(timeout=5)
    results.append(("Verbindung mit Zugriff ok", connected is True, f"connected={connected}"))

    msg1 = await comm.receive_json_from(timeout=5)
    results.append(
        ("connected-Message mit User-Info", msg1.get("type") == "connected" and "user" in msg1, str(msg1)[:120])
    )
    results.append(
        ("Access-Level edit für Autor", (msg1.get("user") or {}).get("access_level") == "edit", str(msg1)[:120])
    )
    msg2 = await comm.receive_json_from(timeout=5)
    results.append(
        (
            "yjs_state initial null (frisches Dokument)",
            msg2.get("type") == "yjs_state" and msg2.get("data") is None,
            str(msg2)[:120],
        )
    )

    # 2c. yjs_save mit HTML → Content aktualisiert + Revision angelegt
    yjs_bytes_1 = b"fake-yjs-state-v2"
    await comm.send_json_to(
        {
            "type": "yjs_save",
            "data": base64.b64encode(yjs_bytes_1).decode(),
            "html": "<p>Kollab Version 2</p>",
        }
    )
    state = await _wait_for(lambda s: s["content"] == "<p>Kollab Version 2</p>")
    results.append(
        (
            "yjs_save: content_encrypted aktualisiert",
            state["content"] == "<p>Kollab Version 2</p>",
            state["content"][:80],
        )
    )
    results.append(("yjs_save: yjs_document persistiert", state["yjs"] == yjs_bytes_1, str(state["yjs"])[:60]))
    results.append(
        (
            "yjs_save: Kollab-Revision angelegt",
            len(state["revisions"]) == 1 and state["revisions"][0][1] == "Automatische Sicherung (Kollaboration)",
            str(state["revisions"]),
        )
    )

    # 2d. Zweites yjs_save kurz danach → gedrosselt (keine neue Revision)
    await comm.send_json_to(
        {
            "type": "yjs_save",
            "data": base64.b64encode(b"fake-yjs-state-v3").decode(),
            "html": "<p>Kollab Version 3</p>",
        }
    )
    state = await _wait_for(lambda s: s["content"] == "<p>Kollab Version 3</p>")
    results.append(
        ("yjs_save 2: content aktualisiert", state["content"] == "<p>Kollab Version 3</p>", state["content"][:80])
    )
    results.append(("yjs_save 2: Revision gedrosselt (10 Min)", len(state["revisions"]) == 1, str(state["revisions"])))

    # 2e. Restore → yjs_document geleert + reload-Broadcast an Clients
    status, data = await _restore_revision(1)
    results.append(("Restore-Endpoint success", status == 200 and data.get("success") is True, f"{status} {data}"))

    reload_msg = None
    try:
        for _ in range(3):
            m = await comm.receive_json_from(timeout=5)
            if m.get("type") == "reload":
                reload_msg = m
                break
    except Exception as e:  # noqa: BLE001
        reload_msg = None
        results.append(("(Debug) reload-Empfang", False, str(e)))
    results.append(("Restore: reload-Broadcast empfangen", reload_msg is not None, str(reload_msg)))

    state = await _get_motion_state()
    results.append(("Restore: yjs_document geleert", state["yjs"] is None, str(state["yjs"])[:60]))
    results.append(
        ("Restore: Inhalt wiederhergestellt", state["content"] == "<p>Kollab Version 2</p>", state["content"][:80])
    )
    # Safety- + Restore-Revision zusätzlich zur Kollab-Revision
    results.append(("Restore: Safety+Restore-Revisionen", len(state["revisions"]) == 3, str(state["revisions"])))

    # 2f. Nach der Reload-Aufforderung ist diese Verbindung veraltet: Ein spätes yjs_save
    # (Tab verborgen, beforeunload) darf den wiederhergestellten Stand nicht überschreiben (#298)
    await comm.send_json_to(
        {
            "type": "yjs_save",
            "data": base64.b64encode(b"fake-yjs-state-veraltet").decode(),
            "html": "<p>Kollab veraltet</p>",
        }
    )
    antwort = await comm.receive_json_from(timeout=5)
    results.append(("Nach reload: yjs_save verworfen", antwort.get("type") == "yjs_save_rejected", str(antwort)))
    state = await _get_motion_state()
    results.append(("Nach reload: Inhalt unverändert", state["content"] == "<p>Kollab Version 2</p>", state["content"][:80]))
    await comm.disconnect()

    # 2g. Neue Verbindung (wie nach dem Neuladen), weitere Änderung, dann Disconnect des
    # letzten Teilnehmers → Snapshot-Revision
    comm = _make_communicator(user)
    await comm.connect(timeout=5)
    await comm.receive_json_from(timeout=5)  # connected
    await comm.receive_json_from(timeout=5)  # yjs_state
    await comm.send_json_to(
        {
            "type": "yjs_save",
            "data": base64.b64encode(b"fake-yjs-state-v4").decode(),
            "html": "<p>Kollab Version 4</p>",
        }
    )
    await _wait_for(lambda s: s["content"] == "<p>Kollab Version 4</p>")
    await comm.disconnect()
    state = await _wait_for(lambda s: len(s["revisions"]) == 4)
    results.append(
        (
            "Disconnect: Snapshot-Revision vom letzten Teilnehmer",
            len(state["revisions"]) == 4 and state["revisions"][-1][1] == "Automatische Sicherung (Kollaboration)",
            str(state["revisions"]),
        )
    )

    return results


for name, cond, detail in asyncio.run(run_collab_tests()):
    check(name, cond, detail)


# =============================================================================
# 3. AISettings: Verschlüsselung, Provider-Auflösung, Limits, Verbrauch
# =============================================================================
print("=== 3. AISettings + KI-Chat ===")

service = MotionAIService(organization=org, user_id=user.id)
check("KI ohne Konfiguration nicht verfügbar", service.is_available() is False)

STACKIT = "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1"
ai_settings = AISettings.get_settings()
ai_settings.enabled = True
ai_settings.provider = "stackit"
ai_settings.model_name = "modell-smoke"
ai_settings.max_output_tokens = 512
ai_settings.ki_credits_monat = 10000
ai_settings.set_api_key("test-key-123")
ai_settings.save()

check("API-Key verschlüsselt gespeichert", ai_settings.api_key_encrypted is not None)
check("API-Key nicht im Klartext", b"test-key-123" not in bytes(ai_settings.api_key_encrypted))
check("API-Key entschlüsselbar", ai_settings.get_api_key() == "test-key-123")
check("Base-URL der Vorlage (STACKIT)", ai_settings.get_effective_base_url() == STACKIT)

service = MotionAIService(organization=org, user_id=user.id)
check("KI mit AISettings verfügbar", service.is_available() is True)
quota = service.get_quota_status()
check("Quota: freie Credits aus AISettings", quota["limit"] == 10000 and quota["used"] == 0, str(quota))


def _mock_httpx_client(response_json):
    mock_resp = MagicMock()
    mock_resp.json.return_value = response_json
    mock_resp.raise_for_status.return_value = None
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = False
    mock_client.post.return_value = mock_resp
    return mock_client


# 3a. Chat über den View — sendet Dokumentkontext mit, bucht Tokens
openai_response = {
    "choices": [{"message": {"content": "Zusammenfassung: Es geht um Spielplätze."}}],
    "usage": {"total_tokens": 123},
}
mock_client = _mock_httpx_client(openai_response)
with patch("apps.work.motions.services.httpx.Client", return_value=mock_client):
    resp = client.post(
        f"/work/{org.slug}/documents/ai/",
        {
            "action": "chat",
            "text": "<p>Antrag über neue Spielplätze im Stadtteil</p>",
            "instruction": "Fasse den Antrag zusammen",
            "motion_type": "motion",
            "selected_text": "",
            "history": "[]",
        },
    )
check("Chat-Endpoint 200", resp.status_code == 200, f"got {resp.status_code}")
data = resp.json()
check(
    "Chat success + Inhalt", data.get("success") is True and "Spielplätze" in data.get("content", ""), str(data)[:200]
)
check("Chat: Tokens in Response", data.get("tokens_used") == 123, str(data.get("tokens_used")))
check(
    "Chat: Quota in Response (Restkontingent-Update)",
    # 123 Token auf der Stufe „mittel“ sind weniger als ein Credit; der Stand rundet auf ganze Credits auf
    (data.get("quota") or {}).get("used") == 1 and (data.get("quota") or {}).get("limit") == 10000,
    str(data.get("quota")),
)

call_args = mock_client.post.call_args
called_url = call_args.args[0] if call_args.args else call_args.kwargs.get("url", "")
payload = call_args.kwargs.get("json") or {}
headers = call_args.kwargs.get("headers") or {}
messages = payload.get("messages") or []
system_texts = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
# Die Adresse der Chat-Schnittstelle bildet nur ki_anbieter (Wächtertest test_keine_nicht_eu_endpunkte)
erwartet = endpunkt_fuer_work(org)
check(
    "Endpunkt: Chat-Schnittstelle der Vorlage (STACKIT)",
    erwartet is not None and called_url == erwartet.chat_url and called_url.startswith(STACKIT + "/"),
    called_url,
)
check("Endpunkt: Bearer-Auth", headers.get("Authorization") == "Bearer test-key-123", str(headers))
check("Endpunkt: Modell aus AISettings", payload.get("model") == "modell-smoke", str(payload.get("model")))
check(
    "Chat sendet Dokumentkontext mit",
    "Dokumentkontext" in system_texts and "Spielplätze" in system_texts,
    system_texts[:200],
)
check(
    "max_output_tokens aus AISettings greift (Cap 512)",
    payload.get("max_tokens") == 512,
    str(payload.get("max_tokens")),
)

used = OrganizationAITokenUsage.get_tokens_used(org, OrganizationAITokenUsage.PERIOD_MONTH)
check("Verbrauch gebucht (123 Tokens, Monat)", used == 123, str(used))
used_day = OrganizationAITokenUsage.get_tokens_used(org, OrganizationAITokenUsage.PERIOD_DAY)
check("Verbrauch gebucht (Tag)", used_day == 123, str(used_day))

# 3b. Keine freien Credits und kein Guthaben → klare Fehlermeldung, kein Aufruf beim Anbieter
org.ki_credits_monat = 0
org.save(update_fields=["ki_credits_monat"])
mock_client = _mock_httpx_client(openai_response)
with patch("apps.work.motions.services.httpx.Client", return_value=mock_client):
    resp = client.post(
        f"/work/{org.slug}/documents/ai/",
        {"action": "chat", "text": "<p>x</p>", "instruction": "Hallo", "motion_type": "motion", "history": "[]"},
    )
check("Limit überschritten → Fehlerstatus", resp.status_code == 500, f"got {resp.status_code}")
err = resp.json().get("error", "")
check("Fehlermeldung 'KI-Credits sind aufgebraucht'", "KI-Credits sind aufgebraucht" in err, err)
check("Limit: kein HTTP-Call an Provider", mock_client.post.call_count == 0, str(mock_client.post.call_count))

# 3c. KI für die Organisation abgeschaltet → nicht verfügbar (503)
org.ai_enabled = False
org.save(update_fields=["ai_enabled"])
service = MotionAIService(organization=org, user_id=user.id)
check("KI aus → is_available False", service.is_available() is False)
resp = client.post(
    f"/work/{org.slug}/documents/ai/",
    {"action": "chat", "text": "<p>x</p>", "instruction": "Hallo", "motion_type": "motion", "history": "[]"},
)
check("KI aus → Endpoint 503", resp.status_code == 503, f"got {resp.status_code}")

# zurück auf Default (leer = AISettings-Standard), KI wieder an
org.ki_credits_monat = None
org.ai_enabled = True
org.save(update_fields=["ki_credits_monat", "ai_enabled"])

# 3d. Nicht freigegebener Host (direkt in der Datenbank): kein Aufruf, kein Rückfall
AISettings.objects.filter(pk=1).update(
    provider="eigener", base_url="https://ki.beispiel.example/v1", anzeigename="Fremd", verarbeitungsort="unbekannt"
)
cache.delete(AISettings.CACHE_KEY)
service = MotionAIService(organization=org, user_id=user.id)
check("Gesperrter Host → is_available False", service.is_available() is False)
mock_client = _mock_httpx_client(openai_response)
with patch("apps.work.motions.services.httpx.Client", return_value=mock_client):
    resp = client.post(
        f"/work/{org.slug}/documents/ai/",
        {"action": "chat", "text": "<p>x</p>", "instruction": "Hallo", "motion_type": "motion", "history": "[]"},
    )
check("Gesperrter Host → Endpoint 503", resp.status_code == 503, f"got {resp.status_code}")
check("Gesperrter Host: kein HTTP-Call", mock_client.post.call_count == 0, str(mock_client.post.call_count))

# 3e. Zurück auf die Vorlage: zweiter Aufruf, Verbrauch kumuliert
AISettings.objects.filter(pk=1).update(provider="stackit", base_url="", anzeigename="", verarbeitungsort="")
cache.delete(AISettings.CACHE_KEY)
mock_client = _mock_httpx_client(
    {"choices": [{"message": {"content": "Zweite Antwort."}}], "usage": {"total_tokens": 60}}
)
with patch("apps.work.motions.services.httpx.Client", return_value=mock_client):
    resp = client.post(
        f"/work/{org.slug}/documents/ai/",
        {
            "action": "chat",
            "text": "<p>Antrag über Radwege</p>",
            "instruction": "Prüfe den Antrag",
            "motion_type": "motion",
            "history": "[]",
        },
    )
check("Zweiter Aufruf: Endpoint 200", resp.status_code == 200, f"got {resp.status_code}")
check("Zweiter Aufruf: Tokens", resp.json().get("tokens_used") == 60, str(resp.json().get("tokens_used")))

used_after = OrganizationAITokenUsage.get_tokens_used(org, OrganizationAITokenUsage.PERIOD_MONTH)
check("Verbrauch kumuliert (123+60)", used_after == 183, str(used_after))


# =============================================================================
# 4. KI-Panel im Editor: Kontingentanzeige
# =============================================================================
print("=== 4. KI-Panel: Kontingentanzeige ===")
resp = client.get(f"{DOCS}/{motion.id}/")
check("Editor-Seite 200 (KI konfiguriert)", resp.status_code == 200, f"got {resp.status_code}")
html = resp.content.decode()
check("KI-Panel aktiv (kein 'nicht eingerichtet')", "noch nicht eingerichtet" not in html)
stand = MotionAIService(organization=org, user_id=user.id).get_quota_status()
check("Kontingentanzeige im Panel", "KI-Credits: " in html)
check("aiQuotaLimit initialisiert (10000)", '"aiQuotaLimit": 10000' in html)
check(f"aiQuotaUsed initialisiert ({stand['used']})", f'"aiQuotaUsed": {stand["used"]}' in html)
check("Quota-Update aus AI-Response verdrahtet", "data.quota" in bundle)
check("Übernehmen-Button (Einfügen)", "applyAiContent(" in html)

print()
print(f"=== Ergebnis: {PASS} OK, {FAIL} FAIL ===")
sys.exit(1 if FAIL else 0)
