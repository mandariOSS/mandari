# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Work als Client einer Verwaltung in einer anderen mandari-Installation (Issue #542).

Getrennte Installationen im Test: Work spricht die Gegenstelle nur über HTTP an. Der Transport stellt jede Anfrage über
den Django-Testclient (``DjangoTransport``), also durch Adressen, Anmeldung und Views der Session-Seite
(``/api/v1/befehle/``, Session-API v1). Work selbst liest dabei keine Session-Tabellen: Die Verbindung kennt keinen
Session-Mandanten dieser Datenbank, die Einreichung gehört dort nur zum Token.

Geprüft: Verbinden (Adresse und Token dort geprüft, Token verschlüsselt), Einreichen mit Quittung, Wiederholung mit
demselben Schlüssel ohne zweiten Antrag, Rückmeldestand mit Ereignissen wie in derselben Installation, Schutz gegen
interne Adressen und große Antworten, Wartezeiten der Gegenstelle, Tokenwechsel und gestörte Verbindung, Demo.
"""

from __future__ import annotations

import gzip
import time
import types
from datetime import timedelta
from typing import Any, cast

import httpcore
import httpx
import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection as db_connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.common.feldverschluesselung import fuer_massenschreiben
from apps.session.commands import token_actor_ref
from apps.session.models import SessionAPIToken, SessionApplication, SessionFile, SessionTenant
from apps.work.befehle import einreichung
from apps.work.motions import administration_feedback, ris_submission, verwaltung_entfernt
from apps.work.motions.models import (
    AdministrationConnection,
    Motion,
    MotionAdministrationEvent,
    MotionDocument,
    RemoteSubmission,
)
from hub.commands import Command, CommandError, InProcessClient, dispatch
from hub.commands.tests.hilfen import DjangoTransport
from insight_core.services import safe_fetch

pytestmark = pytest.mark.django_db

#: Tabellen mit Daten von Session, die Work in einer anderen Installation nie liest
SESSION_DATEN = tuple(f'"{modell._meta.db_table}"' for modell in (SessionApplication, SessionAPIToken, SessionFile))

#: Der Transport der Installation, bevor die Fixture ihn durch den Testclient ersetzt
ECHTER_TRANSPORT = verwaltung_entfernt.transport

ADRESSE = "https://ris.musterstadt.example"
RUECKMELDUNG = f"{ADRESSE}/api/v1/session/musterstadt/applications/{{id}}/feedback/"
EDITOR = [
    "dashboard.view",
    "motions.view",
    "motions.edit",
    "motions.submit_to_ris",
    "motions.approve",
    "faction.manage",
]
INHALT = "<h2>Beschlussvorschlag</h2><p>Die Verwaltung plant einen Radweg.</p><h2>Begründung</h2><p>Sicherheit.</p>"


@pytest.fixture(autouse=True)
def gegenstelle(monkeypatch: pytest.MonkeyPatch, settings: Any, tmp_path: Any) -> list[httpx.Request]:
    """Die andere Installation antwortet über den Django-Testclient; ihr Name löst öffentlich auf (ohne DNS)."""
    settings.MEDIA_ROOT = tmp_path
    settings.DEMO_INSTANCE = False
    cache.clear()
    anfragen: list[httpx.Request] = []

    class Mitschnitt(DjangoTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            anfragen.append(request)
            return super().handle_request(request)

    monkeypatch.setattr(
        verwaltung_entfernt,
        "transport",
        lambda **grenzen: verwaltung_entfernt._Begrenzt(Mitschnitt(), **grenzen),
    )
    monkeypatch.setattr(safe_fetch, "_resolve", lambda host: ["93.184.216.34"])
    return anfragen


@pytest.fixture
def verwaltung() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def token(verwaltung: SessionTenant) -> tuple[SessionAPIToken, str]:
    return cast(
        tuple[SessionAPIToken, str],
        SessionAPIToken.create_token(verwaltung, "Fraktion Test", can_submit_applications=True),
    )


@pytest.fixture
def autorin(org: Any, make_member: Any) -> Any:
    return make_member(org, EDITOR, email="autorin@example.org")


@pytest.fixture
def verbunden(org: Any, autorin: Any, token: tuple[SessionAPIToken, str]) -> AdministrationConnection:
    return cast(AdministrationConnection, ris_submission.connect_remote(org, token[1], autorin, ADRESSE))


@pytest.fixture
def antrag(org: Any, autorin: Any, verbunden: Any) -> Motion:
    motion = Motion.objects.create(
        organization=org, author=autorin, title="Radweg Hauptstraße", visibility="organization", status="approved"
    )
    cast(Any, motion).set_content_encrypted(INHALT)
    motion.save()
    return motion


def _einreichen(antrag: Motion, autorin: Any) -> Any:
    return ris_submission.submit_motion(antrag, autorin, ris_submission.build_prefill(antrag))


def _fehler(aufruf: Any, *args: Any) -> str:
    with pytest.raises(verwaltung_entfernt.VerwaltungError) as fehler:
        aufruf(*args)
    return fehler.value.code


# =============================================================================
# Verbinden
# =============================================================================


def test_verbinden_prueft_dort_und_legt_den_token_verschluesselt_ab(
    verbunden: AdministrationConnection, verwaltung: SessionTenant, token: tuple[SessionAPIToken, str]
) -> None:
    verbindung = AdministrationConnection.objects.get(pk=verbunden.pk)

    assert verbindung.is_remote and verbindung.tenant_id is None
    assert (verbindung.remote_url, verbindung.remote_tenant, verbindung.tenant_name) == (
        ADRESSE,
        f"session:{verwaltung.pk}",
        "Stadt Musterstadt",
    )
    # Nur der Pfad der Gegenstelle, an die eingetragene Adresse gehängt
    assert verbindung.remote_feedback_url == RUECKMELDUNG
    assert token[1].encode() not in bytes(verbindung.token_encrypted or b"")
    assert verbindung.get_remote_token() == token[1]
    assert ris_submission.connection_state(verbindung) == (True, "")


def test_verbinden_ueber_die_seite(org: Any, autorin: Any, token: tuple[SessionAPIToken, str]) -> None:
    client = Client()
    client.force_login(autorin.user)
    seite = reverse("work:organization_ris_settings", kwargs={"org_slug": org.slug})

    antwort = client.post(seite, {"action": "connect", "token": token[1], "address": f"{ADRESSE}/"})

    assert antwort.status_code == 302
    verbindung = AdministrationConnection.objects.get(organization=org)
    assert verbindung.is_remote and verbindung.remote_url == ADRESSE
    inhalt = client.get(seite).content.decode()
    assert "Stadt Musterstadt" in inhalt and ADRESSE in inhalt


@pytest.mark.parametrize(
    ("adresse", "code"),
    [
        ("https://127.0.0.1", "internes_netz"),
        ("https://10.0.0.5:8443", "internes_netz"),
        ("https://[::1]", "internes_netz"),
        ("http://ris.musterstadt.example", "nur_https"),
        ("ftp://ris.musterstadt.example", "adresse"),
        ("https://nutzer:geheim@ris.musterstadt.example", "adresse"),
        ("https://ris.musterstadt.example/?x=1", "adresse"),
        ("ris.musterstadt.example", "adresse"),
    ],
)
def test_schutz_gegen_interne_und_ungueltige_adressen(adresse: str, code: str) -> None:
    assert _fehler(verwaltung_entfernt.adresse_pruefen, adresse) == code


def test_name_mit_interner_adresse_wird_abgelehnt(monkeypatch: pytest.MonkeyPatch, token: Any) -> None:
    monkeypatch.setattr(safe_fetch, "_resolve", lambda host: ["10.1.2.3"])
    assert _fehler(verwaltung_entfernt.pruefen, ADRESSE, token[1]) == "internes_netz"


def test_falscher_token_und_demo(org: Any, autorin: Any, settings: Any) -> None:
    with pytest.raises(ris_submission.SubmissionError, match="abgelehnt"):
        ris_submission.connect_remote(org, "z" * 64, autorin, ADRESSE)
    settings.DEMO_INSTANCE = True
    with pytest.raises(ris_submission.SubmissionError, match="Demo"):
        ris_submission.connect_remote(org, "z" * 64, autorin, ADRESSE)
    assert not AdministrationConnection.objects.filter(organization=org).exists()


def test_rueckmeldeadresse_nur_als_pfad_der_installation(monkeypatch: pytest.MonkeyPatch, token: Any) -> None:
    """Nennt die Gegenstelle einen anderen Host, ruft Work trotzdem nur die eingetragene Installation ab."""
    antwort: dict[str, Any] = {
        "mandant": "session:00000000-0000-4000-8000-000000000001",
        "name": "Stadt",
        "kurzname": "stadt",
        "befehle": ["submission.submit"],
        "rueckmeldung": "https://anderswo.example/api/v1/session/stadt/applications/{id}/feedback/",
    }
    monkeypatch.setattr(
        verwaltung_entfernt, "transport", lambda: httpx.MockTransport(lambda request: httpx.Response(200, json=antwort))
    )
    gegenstelle = verwaltung_entfernt.pruefen(ADRESSE, token[1])
    assert gegenstelle.rueckmeldung == f"{ADRESSE}/api/v1/session/stadt/applications/{{id}}/feedback/"

    antwort["rueckmeldung"] = f"{ADRESSE}/ohne-kennung/"
    assert _fehler(verwaltung_entfernt.pruefen, ADRESSE, token[1]) == "antwort"


def test_adresse_in_einer_schreibweise() -> None:
    assert verwaltung_entfernt.adresse_pruefen("https://RIS.Musterstadt.example:443/") == ADRESSE
    assert verwaltung_entfernt.adresse_pruefen("https://ris.musterstadt.example:8443/ris") == f"{ADRESSE}:8443/ris"


@pytest.mark.parametrize(
    ("kodierung", "inhalt"),
    [
        # Mehrfach gepackt: wenige hundert Bytes, entpackt Hunderte Megabyte
        ("gzip, gzip", gzip.compress(gzip.compress(b"\0" * (20 * 1024 * 1024)))),
        # Einfach gepackt, entpackt über der Grenze
        ("gzip", gzip.compress(b"\0" * (verwaltung_entfernt.MAX_ANTWORT * 4))),
    ],
)
def test_gepackte_antworten_bleiben_in_der_grenze(
    monkeypatch: pytest.MonkeyPatch, token: Any, kodierung: str, inhalt: bytes
) -> None:
    monkeypatch.setattr(
        verwaltung_entfernt,
        "transport",
        lambda: verwaltung_entfernt._Begrenzt(
            # Als Strom wie aus dem Netz: Mit ``content=`` entpackte httpx schon beim Anlegen
            httpx.MockTransport(
                lambda request: httpx.Response(
                    200, headers={"Content-Encoding": kodierung}, stream=httpx.ByteStream(inhalt)
                )
            )
        ),
    )
    assert len(inhalt) < verwaltung_entfernt.MAX_ANTWORT
    assert _fehler(verwaltung_entfernt.pruefen, ADRESSE, token[1]) == "nicht_erreichbar"


class _Langsam(httpcore.NetworkStream):
    """Verbindung, die festhält, mit welcher Zeitgrenze gelesen und geschrieben wird."""

    def __init__(self) -> None:
        self.grenzen: list[float | None] = []

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        self.grenzen.append(timeout)
        return b""

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.grenzen.append(timeout)

    def close(self) -> None:
        pass


def test_frist_gilt_fuer_jede_netzoperation() -> None:
    """Verbindungsaufbau, Senden und Kopf der Antwort: jede Operation höchstens mit der Restzeit des Aufrufs."""
    frist = verwaltung_entfernt._Frist()
    innen = _Langsam()
    stream = verwaltung_entfernt._FristStream(innen, frist)

    stream.read(10, timeout=10.0)
    frist.bis = time.monotonic() + 2
    stream.write(b"x", timeout=10.0)
    stream.read(10, timeout=None)
    assert innen.grenzen[0] == 10.0
    assert all(grenze is not None and grenze <= 2 for grenze in innen.grenzen[1:])

    frist.bis = time.monotonic() - 1
    with pytest.raises(httpcore.ReadTimeout):
        stream.read(10, timeout=10.0)
    with pytest.raises(httpcore.WriteTimeout):
        stream.write(b"x", timeout=10.0)

    class Backend(httpcore.NetworkBackend):
        def connect_tcp(self, *args: Any, **kwargs: Any) -> httpcore.NetworkStream:
            return innen

    with pytest.raises(httpcore.ConnectTimeout):
        verwaltung_entfernt._FristBackend(Backend(), frist).connect_tcp("ris.musterstadt.example", 443, timeout=5.0)


def test_echter_transport_setzt_die_frist_vor_das_gepruefte_backend() -> None:
    transport = ECHTER_TRANSPORT()
    assert isinstance(transport, verwaltung_entfernt._Begrenzt) and transport.frist is not None
    backend = cast(Any, transport.innen)._pool._network_backend
    assert isinstance(backend, verwaltung_entfernt._FristBackend)
    assert type(backend.innen).__name__ == "_PinnedBackend"
    transport.close()


def test_zu_grosse_antwort_bricht_ab(monkeypatch: pytest.MonkeyPatch, token: Any) -> None:
    gross = b"x" * (verwaltung_entfernt.MAX_ANTWORT + 1)
    monkeypatch.setattr(
        verwaltung_entfernt,
        "transport",
        lambda: verwaltung_entfernt._Begrenzt(httpx.MockTransport(lambda request: httpx.Response(200, content=gross))),
    )
    assert _fehler(verwaltung_entfernt.pruefen, ADRESSE, token[1]) == "nicht_erreichbar"


# =============================================================================
# Einreichen
# =============================================================================


def test_einreichen_bei_der_anderen_installation(
    antrag: Motion, autorin: Any, token: tuple[SessionAPIToken, str], gegenstelle: list[httpx.Request]
) -> None:
    MotionDocument.objects.create(
        motion=antrag, file=SimpleUploadedFile("Plan.pdf", b"%PDF-1.4 Plan"), filename="Plan.pdf", file_size=13
    )
    gegenstelle.clear()
    # Getrennte Daten: Abfragen der Gegenstelle laufen nur innerhalb der HTTP-Aufrufe (Transport); was Work außerhalb
    # davon abfragt, berührt keine Daten von Session (Anträge, Zugänge, Anlagen)
    fenster: list[tuple[int, int]] = []
    with CaptureQueriesContext(db_connection) as abfragen:

        class Gemessen(DjangoTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                gegenstelle.append(request)
                vorher = len(abfragen.captured_queries)
                try:
                    return super().handle_request(request)
                finally:
                    fenster.append((vorher, len(abfragen.captured_queries)))

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(verwaltung_entfernt, "transport", lambda: verwaltung_entfernt._Begrenzt(Gemessen()))
            eingereicht = _einreichen(antrag, autorin)

    innerhalb = {i for anfang, ende in fenster for i in range(anfang, ende)}
    work_seite = [q["sql"] for i, q in enumerate(abfragen.captured_queries) if i not in innerhalb]
    session_daten = [sql for sql in work_seite if any(t in sql for t in SESSION_DATEN)]
    assert not session_daten, session_daten

    assert isinstance(eingereicht, RemoteSubmission)
    antrag.refresh_from_db()
    assert antrag.status == "submitted" and antrag.session_application_id is None
    dort = SessionApplication.objects.get(pk=eingereicht.application_id)
    # Bei der Verwaltung gehört die Einreichung zum Token, nicht zu einer Organisation dieser Installation
    assert (dort.submitted_via_token_id, dort.submitting_organization_id) == (token[0].pk, None)
    assert eingereicht.reference == dort.reference and eingereicht.tenant_name == "Stadt Musterstadt"
    assert MotionAdministrationEvent.objects.filter(motion=antrag, key=f"{dort.pk}:antrag:submitted").exists()
    # Nur HTTP: Befehl an den Weg zwischen Installationen, dann der Rückmeldestand über die Session-API v1
    assert [(r.method, r.url.path) for r in gegenstelle] == [
        ("POST", "/api/v1/befehle/submission.submit/v1"),
        ("GET", f"/api/v1/session/musterstadt/applications/{dort.pk}/feedback/"),
    ]
    assert all(r.headers["Authorization"] == f"Bearer {token[1]}" for r in gegenstelle)
    assert gegenstelle[0].headers["Idempotency-Key"].strip('"').startswith(f"work.motion.{antrag.pk}.")
    # Der Anhang ging als multipart/form-data mit und liegt bei der Verwaltung nichtöffentlich am Antrag
    assert gegenstelle[0].headers["Content-Type"].startswith("multipart/form-data")
    (anlage,) = SessionFile.objects.filter(application=dort, is_application_pdf=False)
    assert (anlage.name, anlage.is_public) == ("Plan.pdf", False)
    feedback = administration_feedback.feedback_for(antrag)
    assert feedback is not None and feedback.application_reference == dort.reference


def test_wiederholung_mit_demselben_schluessel_ohne_zweiten_antrag(antrag: Motion, autorin: Any) -> None:
    """Zwei gleichzeitige Klicks (der zweite sieht die Vormerkung noch nicht): dieselbe Quittung der Gegenstelle."""
    daten = ris_submission.build_prefill(antrag)
    erste = ris_submission.send_submission(antrag, autorin, daten)
    RemoteSubmission.objects.filter(motion=antrag).delete()
    zweite = ris_submission.send_submission(Motion.objects.get(pk=antrag.pk), autorin, daten)

    assert erste == zweite
    assert SessionApplication.objects.count() == 1


def test_festhalten_nur_mit_abrufbarem_antrag(antrag: Motion, autorin: Any, verwaltung: SessionTenant) -> None:
    """``via: entfernt`` hält nur einen Antrag fest, den die Verbindung mit ihrem Token sieht."""
    fremd, _roh = SessionAPIToken.create_token(verwaltung, "Andere Fraktion", can_submit_applications=True)
    quittung = dispatch(
        Command(
            name="submission.submit",
            body={
                "application_type": "motion",
                "title": "Fremder Antrag",
                "resolution_proposal": "Etwas beschließen.",
                "justification": "Weil.",
                "submitter": {"name": "Andere", "email": "andere@example.org"},
            },
            idempotency_key="fremd-1",
            tenant_ref=f"session:{verwaltung.pk}",
            actor_ref=token_actor_ref(fremd),
        )
    )
    # Selbst vorgemerkt: Den Antrag des anderen Tokens sieht die Verbindung bei der Verwaltung nicht
    verbindung = ris_submission.get_connection(antrag.organization)
    ris_submission.remember_remote_receipt(antrag, verbindung, quittung, autorin)
    befehl = Command(
        name=einreichung.FESTHALTEN,
        body=einreichung.inhalt(antrag, quittung.aggregate_id, einreichung.ENTFERNT),
        idempotency_key="festhalten-1",
        tenant_ref=f"org:{antrag.organization_id}",
        actor_ref=f"user:{autorin.user_id}",
    )
    with pytest.raises(CommandError) as fehler:
        InProcessClient().send(befehl)
    assert fehler.value.problem.status == 404
    assert not RemoteSubmission.objects.filter(feedback_at__isnull=False).exists()


def test_festhalten_nur_durch_die_einreichende_person(org: Any, antrag: Motion, autorin: Any, make_member: Any) -> None:
    """Wie in derselben Installation: Ein anderes Mitglied hängt den Antrag nicht an ein Dokument."""
    receipt = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    kollegin = make_member(org, EDITOR, email="kollegin@example.org")
    # Sie darf das Dokument bearbeiten (federführend), hat den Antrag aber nicht eingereicht
    Motion.objects.filter(pk=antrag.pk).update(responsible=kollegin)
    befehl = Command(
        name=einreichung.FESTHALTEN,
        body=einreichung.inhalt(antrag, receipt.aggregate_id, einreichung.ENTFERNT),
        idempotency_key="festhalten-2",
        tenant_ref=f"org:{org.pk}",
        actor_ref=f"user:{kollegin.user_id}",
    )
    with pytest.raises(CommandError) as fehler:
        InProcessClient().send(befehl)
    assert fehler.value.problem.status == 404

    befehl = Command(
        name=einreichung.FESTHALTEN,
        body=einreichung.inhalt(antrag, receipt.aggregate_id, einreichung.ENTFERNT),
        idempotency_key="festhalten-3",
        tenant_ref=f"org:{org.pk}",
        actor_ref=f"user:{autorin.user_id}",
    )
    assert InProcessClient().send(befehl).data["recorded"] is True


def test_einreichen_ueber_die_seite_meldet_die_eingangsnummer(antrag: Motion, autorin: Any) -> None:
    client = Client()
    client.force_login(autorin.user)
    seite = reverse("work:document_submit_ris", kwargs={"org_slug": antrag.organization.slug, "motion_id": antrag.pk})
    formular = {
        **{name: wert for name, wert in ris_submission.build_prefill(antrag).items() if isinstance(wert, str)},
        "confirm": "on",
    }

    antwort = client.post(seite, formular, follow=True)

    nummer = RemoteSubmission.objects.get(motion=antrag).reference
    assert f"Eingangsnummer bei Stadt Musterstadt: {nummer}" in antwort.content.decode()


# =============================================================================
# Rückmeldestand
# =============================================================================


def test_rueckmeldung_wie_in_derselben_installation(antrag: Motion, autorin: Any) -> None:
    eingereicht = _einreichen(antrag, autorin)
    SessionApplication.objects.filter(pk=eingereicht.application_id).update(
        status="received", received_at=timezone.now()
    )

    assert administration_feedback.sync_remote_due() == 1

    eingereicht.refresh_from_db()
    assert eingereicht.feedback["status"] == "received" and eingereicht.sync_error == ""
    assert MotionAdministrationEvent.objects.filter(
        motion=antrag, key=f"{eingereicht.application_id}:antrag:received"
    ).exists()
    antrag.refresh_from_db()
    assert antrag.administration_status == "at_admin"
    # Nicht fällig: kein zweiter Abruf vor Ablauf des Abstands
    assert administration_feedback.sync_remote_due() == 0


def test_wartezeit_der_gegenstelle(antrag: Motion, autorin: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    eingereicht = _einreichen(antrag, autorin)
    monkeypatch.setattr(
        verwaltung_entfernt,
        "transport",
        lambda: httpx.MockTransport(lambda request: httpx.Response(429, headers={"Retry-After": "7200"})),
    )

    administration_feedback.sync_remote(eingereicht)

    eingereicht.refresh_from_db()
    assert eingereicht.sync_error == "ueberlastet"
    assert eingereicht.next_sync_at is not None
    assert eingereicht.next_sync_at > timezone.now() + timedelta(seconds=7000)


def test_tokenwechsel_und_gestoerte_verbindung(
    org: Any, antrag: Motion, autorin: Any, verwaltung: SessionTenant, token: tuple[SessionAPIToken, str]
) -> None:
    eingereicht = _einreichen(antrag, autorin)
    # Die Verwaltung zieht den Token zurück: Abruf scheitert, die Verbindung gilt als gestört
    SessionAPIToken.objects.filter(pk=token[0].pk).update(is_active=False)
    administration_feedback.sync_remote(eingereicht)
    verbindung = ris_submission.get_connection(org)
    assert verbindung is not None and verbindung.remote_error == "anmeldung"
    nutzbar, grund = ris_submission.connection_state(verbindung)
    assert not nutzbar and "abgelehnt" in grund

    # Neuer Token: Die Verbindung ist wieder in Ordnung, der neue Token liegt verschlüsselt an seiner Stelle
    _, neu = SessionAPIToken.create_token(verwaltung, "Fraktion Test neu", can_submit_applications=True)
    ris_submission.connect_remote(org, neu, autorin, ADRESSE)
    verbindung = ris_submission.get_connection(org)
    assert verbindung is not None and verbindung.get_remote_token() == neu
    assert ris_submission.connection_state(verbindung) == (True, "")


def test_kaputter_stand_der_gegenstelle(antrag: Motion, autorin: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Falsche Typen, lange Kennungen und Zeiten ohne Zone: gespeichert wird nur die bereinigte Form."""
    eingereicht = _einreichen(antrag, autorin)
    kaputt = {
        "id": str(eingereicht.application_id),
        "status": "received",
        "reference": "A" * 500,
        "paper": "kein Objekt",
        "stations": [
            {"order": "1", "public": True, "key": "x" * 500, "meeting": "<script>", "start": "2026-12-01T10:00:00"},
            "keine Station",
        ],
        "decision": {"result": "unbekannt"},
    }
    monkeypatch.setattr(
        verwaltung_entfernt, "transport", lambda: httpx.MockTransport(lambda request: httpx.Response(200, json=kaputt))
    )

    administration_feedback.sync_remote(eingereicht)

    eingereicht.refresh_from_db()
    gespeichert = eingereicht.feedback
    assert len(gespeichert["reference"]) == 100 and gespeichert["paper"]["reference"] is None
    (station,) = gespeichert["stations"]
    assert (station["order"], station["key"], station["meeting"]) == (0, "", None)
    assert station["start"].endswith("+00:00") and gespeichert["decision"] is None
    assert all(len(e.key) <= 200 for e in MotionAdministrationEvent.objects.filter(motion=antrag))
    feedback = administration_feedback.feedback_for(antrag)
    assert feedback is not None and feedback.stations[0].start is not None


def test_ohne_aenderung_kein_neuer_stand(antrag: Motion, autorin: Any) -> None:
    eingereicht = _einreichen(antrag, autorin)
    administration_feedback.sync_remote(eingereicht)
    eingereicht.refresh_from_db()
    stand_vorher = eingereicht.feedback_at

    administration_feedback.sync_remote(eingereicht)

    eingereicht.refresh_from_db()
    assert eingereicht.feedback_at == stand_vorher and eingereicht.next_sync_at is not None


def test_gestoerte_gegenstelle_haelt_den_lauf_nicht_auf(
    org: Any, antrag: Motion, autorin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    erste = _einreichen(antrag, autorin)
    zweites = Motion.objects.create(
        organization=org, author=autorin, title="Zweiter Antrag", visibility="organization", status="approved"
    )
    cast(Any, zweites).set_content_encrypted(INHALT)
    zweites.save()
    zweite = _einreichen(zweites, autorin)
    RemoteSubmission.objects.update(next_sync_at=None)
    anfragen: list[httpx.Request] = []

    def nicht_erreichbar(request: httpx.Request) -> httpx.Response:
        anfragen.append(request)
        return httpx.Response(503, headers={"Retry-After": "3600"})

    monkeypatch.setattr(verwaltung_entfernt, "transport", lambda: httpx.MockTransport(nicht_erreichbar))

    assert administration_feedback.sync_remote_due() == 1

    assert len(anfragen) == 1
    for eingereicht in (erste, zweite):
        eingereicht.refresh_from_db()
        assert eingereicht.sync_error == "ueberlastet"
        assert eingereicht.next_sync_at is not None
        assert eingereicht.next_sync_at > timezone.now() + timedelta(minutes=50)


def test_erster_stand_wird_beim_festhalten_uebernommen(antrag: Motion, autorin: Any) -> None:
    """Ist der Antrag beim Festhalten schon eingegangen, gilt das sofort, auch ohne spätere Änderung dort."""
    receipt = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    SessionApplication.objects.filter(pk=receipt.aggregate_id).update(status="received", received_at=timezone.now())

    ris_submission.record_in_work(antrag, autorin, receipt.aggregate_id, key="festhalten", via="entfernt")

    antrag.refresh_from_db()
    assert antrag.administration_status == "at_admin"
    assert MotionAdministrationEvent.objects.filter(
        motion=antrag, key=f"{receipt.aggregate_id}:antrag:received"
    ).exists()
    # Der nächste Abruf mit demselben Stand ändert nichts mehr
    assert administration_feedback.sync_remote(RemoteSubmission.objects.get(motion=antrag)) == []


def test_inhalte_liegen_verschluesselt(antrag: Motion, autorin: Any, verbunden: AdministrationConnection) -> None:
    eingereicht = _einreichen(antrag, autorin)
    roh_verbindung = AdministrationConnection.objects.filter(pk=verbunden.pk).values_list(
        "remote_url_encrypted", "remote_tenant_name_encrypted", "remote_feedback_url_encrypted"
    )[0]
    roh_einreichung = RemoteSubmission.objects.filter(pk=eingereicht.pk).values_list(
        "remote_url_encrypted", "reference_encrypted", "tenant_name_encrypted", "feedback_encrypted"
    )[0]
    for wert in (*roh_verbindung, *roh_einreichung):
        roh = bytes(wert)
        assert roh and b"musterstadt" not in roh.lower() and eingereicht.reference.encode() not in roh
    assert eingereicht.feedback["reference"] == eingereicht.reference


def test_verspaetete_antwort_trifft_nicht_den_neuen_token(
    org: Any, autorin: Any, verbunden: AdministrationConnection, verwaltung: SessionTenant
) -> None:
    alt = AdministrationConnection.objects.get(pk=verbunden.pk)
    _, neu = SessionAPIToken.create_token(verwaltung, "Fraktion Test neu", can_submit_applications=True)
    ris_submission.connect_remote(org, neu, autorin, ADRESSE)

    ris_submission.record_remote_error(alt, "anmeldung")

    assert AdministrationConnection.objects.get(pk=verbunden.pk).remote_error == ""


def test_verspaetete_antwort_nach_erneutem_verbinden_mit_demselben_token(
    org: Any, autorin: Any, verbunden: AdministrationConnection, token: tuple[SessionAPIToken, str]
) -> None:
    """Auch mit demselben Token gilt eine Antwort für die vorige Verbindung nicht für die neue."""
    AdministrationConnection.objects.filter(pk=verbunden.pk).update(connected_at=timezone.now() - timedelta(minutes=5))
    alt = AdministrationConnection.objects.get(pk=verbunden.pk)
    neu = ris_submission.connect_remote(org, token[1], autorin, ADRESSE)
    assert neu.token_hash == alt.token_hash

    ris_submission.record_remote_error(alt, "anmeldung")
    assert AdministrationConnection.objects.get(pk=verbunden.pk).remote_error == ""

    # Eine verspätete Erfolgsmeldung hebt eine Störung der neuen Verbindung ebenso wenig auf
    ris_submission.record_remote_error(neu, "anmeldung")
    alt.remote_checked_at = None
    ris_submission.record_remote_reachable(alt)
    assert AdministrationConnection.objects.get(pk=verbunden.pk).remote_error == "anmeldung"


def test_neu_verbunden_zwischen_senden_und_festhalten(
    org: Any, antrag: Motion, autorin: Any, token: tuple[SessionAPIToken, str]
) -> None:
    """Das Festhalten geht nicht über eine Verbindung, mit der der Antrag nicht gesendet wurde."""
    AdministrationConnection.objects.filter(organization=org).update(connected_at=timezone.now() - timedelta(minutes=5))
    receipt = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    ris_submission.connect_remote(org, token[1], autorin, ADRESSE)

    with pytest.raises(ris_submission.SubmissionError) as fehler:
        ris_submission.record_in_work(antrag, autorin, receipt.aggregate_id, key="festhalten", via="entfernt")

    assert str(fehler.value) == einreichung.VERBINDUNG_GEAENDERT
    # Am Dokument bleibt, wo der Antrag einging (Vormerkung ohne Stand); Status und Abruf bleiben unberührt
    vorgemerkt = RemoteSubmission.objects.get(motion=antrag)
    assert str(vorgemerkt.application_id) == str(receipt.aggregate_id)
    assert vorgemerkt.reference == receipt.reference and vorgemerkt.feedback_at is None
    assert not administration_feedback.remote_due().exists()
    antrag.refresh_from_db()
    assert antrag.administration_status == ""


def test_wechsel_a_b_dann_erneuter_versuch_abgelehnt(
    org: Any, antrag: Motion, autorin: Any, token: tuple[SessionAPIToken, str], gegenstelle: list[httpx.Request]
) -> None:
    """Nach dem Wechsel zwischen Senden und Festhalten entsteht bei der neuen Verwaltung kein zweiter Antrag."""
    AdministrationConnection.objects.filter(organization=org).update(connected_at=timezone.now() - timedelta(minutes=5))
    receipt = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    ris_submission.connect_remote(org, token[1], autorin, ADRESSE)
    with pytest.raises(ris_submission.SubmissionError):
        ris_submission.record_in_work(antrag, autorin, receipt.aggregate_id, key="festhalten", via="entfernt")
    gegenstelle.clear()

    erlaubt, grund = ris_submission.can_submit(antrag, autorin)
    with pytest.raises(ris_submission.SubmissionError) as erneut:
        _einreichen(antrag, autorin)

    assert not erlaubt and receipt.reference in grund
    assert str(erneut.value) == grund
    assert gegenstelle == []
    assert SessionApplication.objects.count() == 1


@pytest.mark.parametrize("geaendert", [False, True])
def test_vormerkung_und_wiederholung_ueber_dieselbe_verbindung(
    antrag: Motion, autorin: Any, gegenstelle: list[httpx.Request], geaendert: bool
) -> None:
    """
    Scheitert nur das Festhalten, sendet die Wiederholung nicht noch einmal, auch nicht nach einer Änderung am Dokument
    (neuer Schlüssel), und vervollständigt die Vormerkung: nur ein Antrag.
    """
    schluessel = ris_submission.idempotency_key(antrag)
    receipt = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    vorgemerkt = RemoteSubmission.objects.get(motion=antrag)
    assert vorgemerkt.feedback_at is None and vorgemerkt.tenant_name == "Stadt Musterstadt"
    assert ris_submission.can_submit(antrag, autorin) == (True, "")
    assert not administration_feedback.remote_due().exists()
    if geaendert:
        # Der Titel ist verschlüsselt (#1695): ohne save() nur über bulk_update mit vorher verschlüsseltem Wert
        antrag.title = "Radweg Hauptstraße (geändert)"
        antrag.updated_at = timezone.now() + timedelta(seconds=1)
        fuer_massenschreiben([antrag], ["title"])
        Motion.objects.bulk_update([antrag], ["title", "updated_at"])
        antrag = Motion.objects.get(pk=antrag.pk)
        assert ris_submission.idempotency_key(antrag) != schluessel
    gegenstelle.clear()

    eingereicht = _einreichen(antrag, autorin)

    assert [request.method for request in gegenstelle] == ["GET"]  # nur der Rückmeldestand, kein zweiter Versand

    assert eingereicht.pk == vorgemerkt.pk and str(eingereicht.application_id) == str(receipt.aggregate_id)
    assert eingereicht.feedback_at is not None and eingereicht.feedback
    assert SessionApplication.objects.count() == 1
    antrag.refresh_from_db()
    assert antrag.administration_status == "submitted"
    assert ris_submission.can_submit(antrag, autorin) == (False, "Dieses Dokument wurde bereits eingereicht.")


def test_wiederholung_der_vormerkung_nur_durch_die_einreichende_person(
    org: Any, antrag: Motion, autorin: Any, make_member: Any, gegenstelle: list[httpx.Request]
) -> None:
    """Ein anderes Mitglied mit Einreichungs- und Bearbeitungsrecht übernimmt die Vormerkung nicht."""
    receipt = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    kollegin = make_member(org, EDITOR, email="kollegin@example.org")
    Motion.objects.filter(pk=antrag.pk).update(responsible=kollegin)
    antrag = Motion.objects.get(pk=antrag.pk)
    gegenstelle.clear()

    erlaubt, grund = ris_submission.can_submit(antrag, kollegin)
    with pytest.raises(ris_submission.SubmissionError) as fehler:
        ris_submission.submit_motion(antrag, kollegin, ris_submission.build_prefill(antrag))

    assert not erlaubt and str(fehler.value) == grund and "nur die Person" in grund
    assert gegenstelle == []
    vormerkung = RemoteSubmission.objects.get(motion=antrag)
    assert vormerkung.eingereicht_von_id == autorin.pk and vormerkung.feedback_at is None
    assert str(vormerkung.application_id) == str(receipt.aggregate_id)
    # Auch der Befehl direkt: nicht die eigene Einreichung
    befehl = Command(
        name=einreichung.FESTHALTEN,
        body=einreichung.inhalt(antrag, receipt.aggregate_id, einreichung.ENTFERNT),
        idempotency_key="festhalten-kollegin",
        tenant_ref=f"org:{org.pk}",
        actor_ref=f"user:{kollegin.user_id}",
    )
    with pytest.raises(CommandError) as abgelehnt:
        InProcessClient().send(befehl)
    assert abgelehnt.value.problem.status == 404 and gegenstelle == []
    # Die einreichende Person schließt ab
    assert ris_submission.can_submit(antrag, autorin) == (True, "")
    eingereicht = _einreichen(antrag, autorin)
    assert eingereicht.feedback_at is not None and SessionApplication.objects.count() == 1


def test_vormerkung_ohne_cache_und_mit_gestoerter_verbindung(antrag: Motion, autorin: Any) -> None:
    """
    Die Vormerkung liegt am Dokument, nicht im Cache; eine inzwischen gestörte Verbindung (etwa ein vorübergehendes
    401 beim Festhalten) hält die Wiederholung nicht auf, denn sie sendet nichts.
    """
    receipt = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    cache.clear()
    verbindung = ris_submission.get_connection(antrag.organization)
    ris_submission.record_remote_error(verbindung, "anmeldung")
    assert not ris_submission.connection_state(ris_submission.get_connection(antrag.organization))[0]

    eingereicht = _einreichen(antrag, autorin)

    assert str(eingereicht.application_id) == str(receipt.aggregate_id) and eingereicht.feedback_at is not None
    assert ris_submission.get_connection(antrag.organization).remote_error == ""
    assert SessionApplication.objects.count() == 1


def test_vormerkung_sperrt_den_email_weg(antrag: Motion, autorin: Any) -> None:
    """Ist der Antrag dort eingegangen, geht auch bei gestörter Verbindung keine Mail hinaus (sonst zweimal dort)."""
    from apps.work.motions import email_submission

    receipt = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    ris_submission.record_remote_error(ris_submission.get_connection(antrag.organization), "anmeldung")

    erlaubt, grund = email_submission.can_submit_by_email(antrag, autorin)

    assert not erlaubt and receipt.reference in grund and "per E-Mail" in grund


def test_zeitplan_schliesst_eine_liegengebliebene_vormerkung_ab(
    org: Any, antrag: Motion, autorin: Any, token: tuple[SessionAPIToken, str]
) -> None:
    """Hält niemand fest, schließt der Zeitplan nach der Frist ab, aber nur über dieselbe Fassung der Verbindung."""
    receipt = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    assert not administration_feedback.remote_due().exists()
    RemoteSubmission.objects.update(
        submitted_at=timezone.now() - administration_feedback.VORMERKUNG_FRIST - timedelta(minutes=1)
    )

    assert administration_feedback.sync_remote_due() == 1

    eingereicht = RemoteSubmission.objects.get(motion=antrag)
    assert eingereicht.feedback_at is not None and str(eingereicht.application_id) == str(receipt.aggregate_id)
    antrag.refresh_from_db()
    assert antrag.administration_status in {"submitted", "at_admin"} and antrag.status == "submitted"


def test_zeitplan_schliesst_eine_vormerkung_nach_wechsel_nicht_ab(
    org: Any, antrag: Motion, autorin: Any, token: tuple[SessionAPIToken, str], gegenstelle: list[httpx.Request]
) -> None:
    AdministrationConnection.objects.filter(organization=org).update(connected_at=timezone.now() - timedelta(minutes=5))
    ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    ris_submission.connect_remote(org, token[1], autorin, ADRESSE)
    RemoteSubmission.objects.update(
        submitted_at=timezone.now() - administration_feedback.VORMERKUNG_FRIST - timedelta(minutes=1)
    )
    gegenstelle.clear()

    administration_feedback.sync_remote_due()

    vormerkung = RemoteSubmission.objects.get(motion=antrag)
    assert vormerkung.feedback_at is None and vormerkung.sync_error == "getrennt"
    assert gegenstelle == []


def test_ohne_verbindung_kein_zweites_lesen(antrag: Motion, autorin: Any, gegenstelle: list[httpx.Request]) -> None:
    """Las der Aufrufer keine Verbindung, sendet ``send_submission`` nicht über eine inzwischen bestehende."""
    gegenstelle.clear()

    with pytest.raises(ris_submission.SubmissionError):
        ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag), connection=None)

    assert gegenstelle == []
    assert not SessionApplication.objects.exists()


def test_naechster_abruf_ab_beginn_des_laufs(
    org: Any, antrag: Motion, autorin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ein langer Sammellauf schiebt spätere Einreichungen nicht hinter den nächsten Lauf."""
    zweites = Motion.objects.create(
        organization=org, author=autorin, title="Zweiter Antrag", visibility="organization", status="approved"
    )
    cast(Any, zweites).set_content_encrypted(INHALT)
    zweites.save()
    einreichungen = [_einreichen(antrag, autorin), _einreichen(zweites, autorin)]
    RemoteSubmission.objects.update(next_sync_at=None)
    beginn = timezone.now()
    uhr = [beginn]
    # Nur die Uhr des Abrufs geht vor: Jeder Abruf dauert hier zehn Minuten
    uhrzeit = types.SimpleNamespace(**{name: getattr(timezone, name) for name in dir(timezone) if name[0] != "_"})
    uhrzeit.now = lambda: uhr[0]
    monkeypatch.setattr(administration_feedback, "timezone", uhrzeit)
    echt = verwaltung_entfernt.rueckmeldung_holen

    def langsam(*args: Any, **kwargs: Any) -> Any:
        try:
            return echt(*args, **kwargs)
        finally:
            uhr[0] += timedelta(minutes=10)

    monkeypatch.setattr(verwaltung_entfernt, "rueckmeldung_holen", langsam)

    assert administration_feedback.sync_remote_due() == 2

    for eingereicht in einreichungen:
        eingereicht.refresh_from_db()
        assert eingereicht.next_sync_at == (
            beginn + administration_feedback.SYNC_INTERVAL - administration_feedback.SYNC_PUFFER
        )


def test_naechster_abruf_am_takt(antrag: Motion, autorin: Any) -> None:
    eingereicht = _einreichen(antrag, autorin)
    SessionApplication.objects.filter(pk=eingereicht.application_id).update(status="received")

    administration_feedback.sync_remote(eingereicht)

    eingereicht.refresh_from_db()
    assert eingereicht.next_sync_at is not None
    assert eingereicht.next_sync_at <= timezone.now() + administration_feedback.SYNC_INTERVAL - timedelta(seconds=50)


@pytest.mark.parametrize(
    ("adresse", "url", "erlaubt"),
    [
        ("https://ris.example/ris", "https://ris.example/ris/api/v1/x", True),
        ("https://ris.example/ris", "https://ris.example/ris", True),
        ("https://ris.example/ris", "https://ris.example/ris-alt/api/v1/x", False),
        ("https://ris.example", "https://ris.example/api/v1/x", True),
        ("https://ris.example", "https://anderswo.example/api/v1/x", False),
        # Punktsegmente, auch kodiert: httpx und Server normalisieren sie erst nach der Prüfung
        ("https://ris.example/ris", "https://ris.example/ris/../ris-alt/api/v1/x", False),
        ("https://ris.example/ris", "https://ris.example/ris/%2e%2e/ris-alt/api/v1/x", False),
        ("https://ris.example/ris", "https://ris.example/ris/.%2E/ris-alt/api/v1/x", False),
        ("https://ris.example/ris", "https://ris.example/ris/./api/v1/x", False),
        ("https://ris.example/ris", "https://ris.example/ris/api%2f..%2f..%2fris-alt/x", False),
        ("https://ris.example/ris", "https://ris.example/ris/api..v1/x", True),
        # Mehrfach kodiert: Jede Normalisierung, die noch einmal dekodiert, ergäbe einen Sprung
        ("https://ris.example/ris", "https://ris.example/ris/%252e%252e/ris-alt/api/v1/x", False),
        ("https://ris.example/ris", "https://ris.example/ris/%25252e%25252E/ris-alt/api/v1/x", False),
        ("https://ris.example/ris", "https://ris.example/ris/api%25252f..%25252fris-alt/x", False),
        ("https://ris.example/ris", "https://ris.example/ris/api%255c..%255cx", False),
        ("https://ris.example/ris", "https://ris.example/ris/%2525252525252e/x", False),
        ("https://ris.example/ris", "https://ris.example/ris/a%2525b/x", True),
    ],
)
def test_pfad_der_installation_an_der_segmentgrenze(adresse: str, url: str, erlaubt: bool) -> None:
    if erlaubt:
        assert verwaltung_entfernt._zieladresse(adresse, url) == url
    else:
        assert _fehler(verwaltung_entfernt._zieladresse, adresse, url) == "antwort"


def test_kaputte_angaben_und_lange_wartezeiten() -> None:
    assert _fehler(verwaltung_entfernt.adresse_pruefen, "https://[::1") == "adresse"
    assert verwaltung_entfernt.warten("9" * 5000) == verwaltung_entfernt.MAX_WARTEN
    assert verwaltung_entfernt.warten("7200") == 7200
    assert verwaltung_entfernt.warten("٣") is None  # keine ASCII-Ziffer
    # Führende Nullen sind zulässig, auch viele
    assert verwaltung_entfernt.warten("000001") == 1
    assert verwaltung_entfernt.warten("0" * 5000 + "60") == 60
    assert verwaltung_entfernt.warten("0000") == 0


def test_punktsegmente_in_adresse_und_rueckmeldeadresse() -> None:
    assert _fehler(verwaltung_entfernt.adresse_pruefen, "https://ris.example/ris/../ris-alt") == "adresse"
    assert _fehler(verwaltung_entfernt.adresse_pruefen, "https://ris.example/ris/%2E%2E/ris-alt") == "adresse"
    for angabe in ("/ris/../ris-alt/{id}/", "/ris/%2e%2e/ris-alt/{id}/", "/ris/api%5c..%5cx/{id}/"):
        assert _fehler(verwaltung_entfernt._rueckmeldeadresse, "https://ris.example/ris", angabe) == "antwort"


def test_langer_name_der_verwaltung(monkeypatch: pytest.MonkeyPatch, token: Any) -> None:
    antwort = {
        "mandant": "session:00000000-0000-4000-8000-000000000001",
        "name": "S" * 255,
        "kurzname": "stadt",
        "befehle": ["submission.submit"],
        "rueckmeldung": "/api/v1/session/stadt/applications/{id}/feedback/",
    }
    monkeypatch.setattr(
        verwaltung_entfernt, "transport", lambda: httpx.MockTransport(lambda request: httpx.Response(200, json=antwort))
    )
    assert verwaltung_entfernt.pruefen(ADRESSE, token[1]).name == "S" * 255


def test_trennen_entfernt_den_token(org: Any, verbunden: AdministrationConnection) -> None:
    from apps.work.organization import services

    assert services.disconnect_ris(org)
    verbindung = AdministrationConnection.objects.get(pk=verbunden.pk)
    assert not verbindung.is_active and verbindung.token_encrypted is None


def test_umgestellte_verbindung_ruft_nicht_ab(antrag: Motion, autorin: Any, org: Any) -> None:
    eingereicht = _einreichen(antrag, autorin)
    verbindung = AdministrationConnection.objects.get(organization=org)
    cast(Any, verbindung).set_remote_url_encrypted("https://anderswo.example")
    verbindung.save(update_fields=["remote_url_encrypted"])

    assert administration_feedback.sync_remote(eingereicht) == []

    eingereicht.refresh_from_db()
    assert eingereicht.sync_error == "getrennt"
